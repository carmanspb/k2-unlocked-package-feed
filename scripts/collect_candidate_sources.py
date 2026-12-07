"""Collect the complete verified candidate source map before dependency approval."""

import argparse
import json
from pathlib import Path
import tempfile
import tomllib

from build_feed import prepare_candidate_inputs


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--selection', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    projects = tomllib.loads((Path(__file__).resolve().parents[1] / 'config/projects.toml').read_text())['projects']
    selection = json.loads(args.selection.read_text())
    with tempfile.TemporaryDirectory() as temp:
        prepared = prepare_candidate_inputs(selection, projects, Path(temp))
        args.output.write_text(json.dumps(prepared['sources'], indent=2, sort_keys=True) + '\n')
