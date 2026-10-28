"""The front end, as far as the server can tell: who gets a sidebar and what is in it, the theme that
follows the system, and the study workspace's markup (chat composer, setup revision, tabs)."""
import re

from conftest import sign_in, wait_for

SEED = "Does heavy-ball momentum help on badly conditioned least squares problems?"


def start_project(client, seed=SEED):
    r = client.post("/api/projects", json={"seed": seed})
    assert r.status_code == 200, r.text
    return r.json()["id"]


def sidebar(html: str) -> str:
    return html[html.index('<aside class="side"'):html.index("</aside>")]


def test_home_examples_read_physics_cs_ml_bio_chemistry(client):
    html = client.get("/new").text
    ul = html[html.index('<ul class="examples"'):html.index("</ul>", html.index('<ul class="examples"'))]
    assert re.findall(r'<b class="field">([^<]+)</b>', ul) == ["Physics", "CS + ML", "Bio", "Chemistry"]
    seeds = re.findall(r'data-seed="([^"]+)"', ul)
    assert len(seeds) == 4 and "damped pendulum" in seeds[0] and "modular arithmetic" in seeds[1]
    assert all("Physics" not in s and "CS + ML" not in s for s in seeds)          # a click fills in the seed, not the label


def test_logged_out_home_has_three_nav_links_and_no_sidebar(client):
    landing = client.get("/").text                                               # the landing page has the same top bar
    assert landing.split("<header")[1].split("</header>")[0] == client.get("/new").text.split("<header")[1].split("</header>")[0] and "<aside" not in landing
    html = client.get("/new").text
    top = html.split("</header>")[0].split("<header")[1]
    nav = top[top.index("<nav"):top.index("</nav>")]
    assert re.findall(r'<a href="([^"]+)"', nav) == ["/library", "/fields", "/how"] and "Log in" not in nav    # the nav: three links, nothing else
    after = top[top.index("</nav>"):]                                             # the way in is by itself, after the nav, in the corner
    assert after.count("<a ") == 1 and '<a class="btn ghost small top-login" href="/login">Log in</a>' in after
    assert "<aside" not in html and "data-side-toggle" not in html and 'href="/logout"' not in html
    assert '<body class="home">' in html                                          # the one-viewport layout, without the sidebar offset
    # the prompt box is a plain form, so it works without JavaScript
    form = html[html.index('<form class="seedbox"'):html.index("</form>")]
    assert 'method="post"' in form and 'action="/start"' in form and 'name="seed"' in form and 'type="submit"' in form
    assert 'aria-label="Start the study"' in form and '<label for="seed"' in form
    assert "Research has" in html and html.count("data-seed=") == 4               # the greeting and the suggestion chips
    assert "Log in" not in client.get("/login").text.split("</header>")[0].split("<header")[1]      # no button to the page you are on


def test_sidebar_lists_the_signed_in_persons_studies_and_nobody_elses(client, make_client):
    sign_in(client)
    mine = start_project(client)
    wait_for(client, mine, {"awaiting_answers"})
    other = make_client(login="someone-else", name="Someone Else")               # same server state, another account
    sign_in(other)
    theirs = start_project(other, "Can a small transformer learn modular arithmetic faster with a curriculum?")
    wait_for(other, theirs, {"awaiting_answers"})

    for path in ("/", "/library", "/fields", "/credits", f"/p/{mine}"):
        side = sidebar(client.get(path).text)
        assert f'href="/p/{mine}"' in side and f"/p/{theirs}" not in side, path
    home = client.get("/").text
    side = sidebar(home)
    assert "Does heavy-ball momentum help" in side                                # no title yet: the start of the seed
    assert 'aria-label="Main"' in side and 'href="/"' in side and 'href="/library"' in side and 'href="/fields"' in side
    assert "Test Researcher" in side and 'href="/logout"' in side and '<a class="who-link" href="/credits"' in side and "500 credits" in side
    assert '<body class="has-side home">' in home and 'href="/login"' not in home
    assert f'href="/p/{mine}" aria-current="page"' not in side                    # not on that study now
    assert f'href="/p/{mine}" aria-current="page"' in sidebar(client.get(f"/p/{mine}").text)
    # the toggle is a real button that says what it controls and whether it is open
    assert home.count('<button class="icon-btn" type="button" data-side-toggle aria-controls="side" aria-expanded="true"') == 2
    assert 'id="side"' in home and '<script src="/static/app.js' in home

    side = sidebar(other.get("/").text)
    assert f'href="/p/{theirs}"' in side and f"/p/{mine}" not in side and "Someone Else" in side

    # once the brief gives the study a title, the sidebar shows the title
    s = wait_for(client, mine, {"awaiting_answers"})
    answers = {q["id"]: q["options"][0] for q in s["questions"]["questions"]}
    assert client.post(f"/api/projects/{mine}/answers", json={"answers": answers}).status_code == 200
    title = wait_for(client, mine, {"awaiting_approval"})["title"]
    assert title and title.replace("&", "&amp;") in sidebar(client.get("/").text)
    client.app_ref.state.runner.wait_idle()
    other.app_ref.state.runner.wait_idle()


def test_theme_follows_the_system_and_dark_is_neutral(client):
    html = client.get("/").text
    assert '<meta name="color-scheme" content="light dark">' in html
    assert html.count('<meta name="theme-color"') == 2 and "prefers-color-scheme: dark" in html
    css = client.get("/static/style.css").text
    light = css[css.index(":root {"):css.index("@media (prefers-color-scheme: dark)")]
    dark = css[css.index("@media (prefers-color-scheme: dark)"):css.index("/* ------------------------------------------------------------ base")]
    token = lambda block, name: re.search(rf"--{name}: (#[0-9a-f]{{6}});", block).group(1)
    rgb = lambda h: tuple(int(h[i:i + 2], 16) for i in (1, 3, 5))
    assert "color-scheme: light dark;" in light
    for name in ("paper", "surface", "wash", "ink", "graphite", "rule", "red"):
        assert token(light, name) != token(dark, name), name                      # every colour has a value in each scheme
    for name in ("paper", "surface", "wash", "side", "rule", "ink"):
        r, g, b = rgb(token(dark, name))
        assert r == g == b, name                                                   # neutral greys: no red tint in dark mode
    assert max(rgb(token(dark, "paper"))) <= 0x14 and min(rgb(token(dark, "ink"))) >= 0xe0      # near black, light text
    assert rgb(token(dark, "surface")) > rgb(token(dark, "paper"))               # raised surfaces are a little lighter
    lr, dr = rgb(token(light, "red")), rgb(token(dark, "red"))
    assert token(light, "red") == "#d9391e" and all(d < l for d, l in zip(dr, lr)) and dr[0] > 0xb0      # the same accent, a bit darker
    # the paper texture is made in the stylesheet: an inline SVG, in light mode only; nothing is fetched from elsewhere
    assert '--texture: url("data:image/svg+xml,' in light and "feTurbulence" in light and "--texture: none;" in dark
    # (url(%23e) is the filter reference inside the inline SVG)
    assert not re.findall(r"url\((?!\s*[\"']?(?:data:|/static/|%23))", css)
    assert "https://" not in css and css.count("http://") == 1                   # the SVG namespace inside the data URI
    assert "user-select: none" in css and "user-select: text" in css and "prefers-reduced-motion: reduce" in css and ":focus-visible" in css
    for page in ("/", "/library", "/login", "/fields"):
        text = client.get(page).text
        for src in re.findall(r'<(?:script|link rel="stylesheet")[^>]*(?:src|href)="([^"]+)"', text):
            assert src.startswith("/static/"), (page, src)                         # no CDN, no framework


def test_study_page_has_the_chat_composer_the_setup_form_and_a_place_for_reviews(client):
    sign_in(client)
    pid = start_project(client)
    wait_for(client, pid, {"awaiting_answers"})
    html = client.get(f"/p/{pid}").text
    assert f'id="thread" data-pid="{pid}"' in html and '<script src="/static/project.js' in html
    # tabs: the conversation first, then one panel per part of the study
    tabs = re.findall(r'role="tab" id="tab-(\w+)" data-tab="\1" aria-controls="panel-\1" aria-selected="(true|false)"', html)
    assert tabs == [("conversation", "true"), ("results", "false"), ("paper", "false"), ("setup", "false"), ("reviews", "false"), ("publish", "false")]      # no Exploration tab: this site offers no swarm (RH_SWARM off)
    for name, _ in tabs:
        assert re.search(rf'id="panel-{name}" role="tabpanel" aria-labelledby="tab-{name}"', html), name
    conversation = html[html.index('id="panel-conversation"'):html.index('id="panel-results"')]
    assert SEED in conversation and 'id="dyn"' in conversation and 'id="logsec"' in conversation and 'id="dyn-late"' in conversation
    # the chat composer, with a label and the note that the assistant only reads
    composer = conversation[conversation.index('<form class="composer" id="chatform"'):conversation.index("</form>")]
    assert '<label for="chatbox"' in composer and '<textarea id="chatbox" name="message"' in composer and 'type="submit"' in composer
    assert "It cannot change the study" in composer and "disabled" not in composer
    assert 'id="chat" role="log"' in conversation
    # changing the setup before approval
    setup = html[html.index('id="panel-setup"'):html.index('id="panel-reviews"')]
    form = setup[setup.index('<form class="revise" id="reviseform"'):setup.index("</form>")]
    assert '<label for="revise-note">Change the setup</label>' in form and 'name="note"' in form and 'type="submit"' in form
    assert "No reviews yet" in html[html.index('id="panel-reviews"'):html.index('id="panel-publish"')]
    assert 'id="rail"' in html and html.count("data-station=") == 8 and 'id="ws-status"' in html

    js = client.get("/static/project.js").text
    for call in ("`/api/projects/${pid}?after=${lastEvent}`", "post('/answers'", "post('/start', {confirm_credits: credits})", "post('/cancel')", "post('/publish'",
                 "post('/brief/revise', {note: text})", "post('/chat', {message: text})", "`/api/projects/${pid}/chat`", "`/p/${pid}/paper.pdf`"):
        assert call in js, call
    for name in ("render", "results", "publish", "brief", "questions", "mdTable", "h", "appendEvents", "tick"):
        assert re.search(rf"\bfunction {name}\(", js), name                        # names other work is merged against
    assert "const post = " in js
    for risky in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval("):
        assert risky not in js, risky                                               # chat and study text go in as text nodes
    assert "createTextNode" in js and "r.status === 409" in js and "r.status === 403" in js
    client.app_ref.state.runner.wait_idle()


def test_other_pages_keep_their_structure(client):
    sign_in(client)
    pid = start_project(client)
    wait_for(client, pid, {"awaiting_answers"})
    projects = client.get("/projects").text
    assert f'<a class="row-title" href="/p/{pid}">' in projects
    library = client.get("/library").text
    assert '<form class="lib-search" method="get" action="/library" role="search">' in library and '<label for="q"' in library
    for path in ("/", "/library", "/login", "/fields", "/credits", "/projects", f"/p/{pid}"):
        body = client.get(path).text
        body = body[body.index("<body"):]
        # the one footer is the privacy policy's link, and a study's own page has none
        assert body.replace('<footer class="site-foot"><a href="/privacy-policy">Privacy policy</a></footer>', "").count("<footer") == 0 and ('<a href="/privacy-policy">Privacy policy</a></footer>' in body) == (not path.startswith("/p/")), path
        for hidden in ('href="/about"', 'href="/registry', 'href="/llms.txt"', 'href="/llms-full.txt"', 'href="/api/', 'href="/feed.', 'href="/sitemap.xml"'):
            assert hidden not in body, (path, hidden)             # machine-facing files work but are not linked anywhere visible
    for path in ("/", "/library", "/login", "/fields", "/credits", "/projects", f"/p/{pid}"):
        text = client.get(path).text
        assert '<a class="skip" href="#main">' in text and '<main id="main">' in text, path
        assert "style=" not in text[text.index("<body"):text.index("</main>")], path            # looks live in the stylesheet
    client.app_ref.state.runner.wait_idle()
