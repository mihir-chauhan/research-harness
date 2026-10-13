#!/bin/sh
# One-time set-up of a rented server (Ubuntu 24.04) as a Stemma executor. Run as root, once, over SSH:
#
#   scp -r deploy/box root@<ip>:/root/box && ssh root@<ip> sh /root/box/setup.sh
#
# What it does: key-only SSH, a firewall that refuses every inbound connection but SSH, automatic security
# updates, Docker, and a control group handed to the executor's container so the kernel can cap each run.
# It opens no port and installs nothing that listens. docs/EXECUTOR.md has the reasons.
set -eu
[ "$(id -u)" = 0 ] || { echo "run as root"; exit 1; }
. /etc/os-release
case "$ID" in ubuntu|debian) ;; *) echo "written for Ubuntu/Debian, this is $ID"; exit 1;; esac
[ -s /root/.ssh/authorized_keys ] || { echo "no SSH key in /root/.ssh/authorized_keys: refusing to switch passwords off"; exit 1; }

export DEBIAN_FRONTEND=noninteractive
apt-get update -q
apt-get install -y -q ca-certificates curl ufw unattended-upgrades fail2ban

# ---- SSH: keys only, root by key only
cat > /etc/ssh/sshd_config.d/10-stemma.conf <<'CONF'
PasswordAuthentication no
KbdInteractiveAuthentication no
PermitRootLogin prohibit-password
X11Forwarding no
MaxAuthTries 3
CONF
if sshd -t; then systemctl reload ssh 2>/dev/null || systemctl reload sshd
else echo "sshd refuses the new settings: taken back, nothing else was changed"; rm -f /etc/ssh/sshd_config.d/10-stemma.conf; exit 1; fi
SSH_PORT=$(sshd -T 2>/dev/null | awk '$1 == "port" {print $2; exit}'); SSH_PORT="${SSH_PORT:-22}"

# ---- firewall: nothing in but SSH; everything out (the executor only ever calls out)
ufw --force reset >/dev/null
ufw default deny incoming
ufw default allow outgoing
ufw limit "$SSH_PORT/tcp"      # the port sshd really listens on, so this cannot lock its owner out
ufw --force enable

# ---- security updates by themselves, with a reboot at 09:30 UTC when one needs it (the site re-queues what was running)
cat > /etc/apt/apt.conf.d/52stemma-unattended <<'CONF'
Unattended-Upgrade::Automatic-Reboot "true";
Unattended-Upgrade::Automatic-Reboot-Time "09:30";
CONF
systemctl enable --now unattended-upgrades fail2ban >/dev/null 2>&1 || true

# ---- Docker, from Docker's own repository
if ! command -v docker >/dev/null 2>&1; then
  install -m 0755 -d /etc/apt/keyrings
  curl -fsSL "https://download.docker.com/linux/$ID/gpg" -o /etc/apt/keyrings/docker.asc
  echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/$ID $VERSION_CODENAME stable" \
    > /etc/apt/sources.list.d/docker.list
  apt-get update -q
  apt-get install -y -q docker-ce docker-ce-cli containerd.io docker-compose-plugin
fi
mkdir -p /etc/docker
[ -f /etc/docker/daemon.json ] || cat > /etc/docker/daemon.json <<'CONF'
{"log-driver": "json-file", "log-opts": {"max-size": "50m", "max-file": "5"}, "live-restore": true}
CONF
# ---- a control group of the executor's own, made at every boot: the kernel caps each run inside it (rhweb/agent/limits.py)
cat > /etc/systemd/system/stemma-cgroup.service <<'CONF'
[Unit]
Description=Control group for Stemma runs
Before=docker.service
[Service]
Type=oneshot
RemainAfterExit=yes
ExecStart=/bin/sh -c 'mkdir -p /sys/fs/cgroup/stemma-runs && echo "+cpu +memory +pids" > /sys/fs/cgroup/cgroup.subtree_control'
[Install]
WantedBy=multi-user.target
CONF
systemctl daemon-reload
systemctl enable --now stemma-cgroup.service
systemctl enable --now docker
systemctl restart docker

# ---- where the executor lives
install -d -m 0700 /opt/stemma
[ -f /opt/stemma/executor.env ] || { install -m 0600 /dev/null /opt/stemma/executor.env; cat /root/box/executor.env.example > /opt/stemma/executor.env; }

echo
echo "cgroup: $(stat -fc %T /sys/fs/cgroup)   (cgroup2fs is what the per-run limits need)"
echo "docker: $(docker --version)"
echo "ufw:    $(ufw status | head -1)"
echo
echo "Next: put the token and the site's address in /opt/stemma/executor.env, then"
echo "  sh /root/box/up.sh        # builds the image and starts the executor"
