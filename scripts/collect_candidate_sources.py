"""Collect the complete verified candidate source map before dependency approval."""

import argparse
import json
from pathlib import Path
import tempfile
import tomllib

from build_feed import platform_database, prepare_candidate_inputs, run


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--selection', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--builder-image-output', type=Path)
    parser.add_argument('--component-baselines', type=Path)
    args = parser.parse_args()
    projects = tomllib.loads((Path(__file__).resolve().parents[1] / 'config/projects.toml').read_text())['projects']
    selection = json.loads(args.selection.read_text())
    with tempfile.TemporaryDirectory() as temp:
        prepared = prepare_candidate_inputs(selection, projects, Path(temp), args.component_baselines)
        if args.builder_image_output:
            alpine = platform_database(prepared['archive'], Path(temp) / 'platform-db', selection['platform']['version'])
            image = f'alpine:{alpine}'
            run('docker', 'pull', image)
            pinned = run('docker', 'image', 'inspect', '--format', '{{index .RepoDigests 0}}', image)
            args.builder_image_output.write_text(pinned + '\n')
        args.output.write_text(json.dumps(prepared['sources'], indent=2, sort_keys=True) + '\n')
