"""Convert this baseline's raw output into the flat metrics JSON rh expects.
usage: adapter.py <raw_output_path> <metrics_json_out>
"""
import json, sys
raw, out = sys.argv[1], sys.argv[2]
metrics = {}
# TODO: parse `raw` and fill metrics with the SAME metric names as research.yaml
json.dump(metrics, open(out, 'w'), indent=2)
