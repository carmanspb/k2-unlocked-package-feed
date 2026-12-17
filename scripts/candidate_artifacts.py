"""Select a candidate artifact from its successful emitting job's exact interval."""

from datetime import datetime
import re

from candidate_sources import github_json
from release_tags import PREFIX

SHA = re.compile(r'[0-9a-f]{40}')
DIGEST = re.compile(r'sha256:[0-9a-f]{64}')
VERSION = r'(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)(?:-(?:alpha|beta)\.[1-9][0-9]*)?'

EMITTING_JOBS = {
    'component-candidate': ('Prepare component payload',
                            re.compile(r'Prepare component payload ' + PREFIX.pattern + VERSION)),
    'service-release-assets': ('Collect metadata and prepare verified service assets',
                               re.compile(r'Prepare service assets v' + VERSION)),
    'platform-release-assets': ('Build and verify artifacts', 'Attach unchanged verified Platform assets',
                                re.compile(r'(?:Prepare|Reuse) Platform v?' + VERSION)),
    'candidate-package-sources': 'Verify complete candidate source selection',
    'candidate-apk-feed': 'Sign and verify candidate APK repository',
    'dependency-plan': 'Resolve and display complete package dependencies',
    'reused-signed-feed': 'Start dependency review or reuse the signed feed',
    'candidate-assembly-inputs': 'Verify signed candidate inputs before integration',
    'firmware-candidate': 'Validate the selected feed and assemble requested firmware',
}


def validate_artifact_attempt(repository, run, artifact, *, request=github_json):
    name = artifact.get('name')
    if name not in EMITTING_JOBS:
        raise ValueError('Unknown emitting job for attempt-pinned candidate artifact')
    select_artifact(repository, run, name, EMITTING_JOBS[name], request=request, artifacts=[artifact])



def timestamp(value):
    if not isinstance(value, str):
        raise ValueError('Expected an immutable GitHub artifact/job timestamp')
    parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
    if parsed.tzinfo is None:
        raise ValueError('Expected a timezone-aware GitHub timestamp')
    return parsed


def records(repository, endpoint, field, request):
    result, page = [], 1
    while True:
        response = request(repository, f'{endpoint}?per_page=100&page={page}')
        batch = response[field]
        result.extend(batch)
        if len(result) >= response.get('total_count', len(result)):
            return result
        if not batch:
            raise ValueError('Incomplete GitHub artifact/job enumeration')
        page += 1


def select_artifact(repository, run, name, job_names, *, request=github_json, artifacts=None):
    """Return the one artifact emitted by a successful job of this run attempt.

    GitHub includes inherited successful jobs in the attempt-specific jobs API
    with their original timestamps. This retains valid earlier-attempt inputs
    after a failed-jobs-only rerun without choosing stale outputs after a full
    rerun. An already selected artifact ID must be read directly, not reselected.
    """
    if (type(run.get('id')) is not int or run['id'] < 1
            or type(run.get('run_attempt')) is not int or run['run_attempt'] < 1
            or run.get('status') != 'completed' or run.get('conclusion') != 'success'
            or run.get('head_repository', {}).get('full_name') != repository
            or not SHA.fullmatch(run.get('head_sha', ''))):
        raise ValueError('Artifact discovery requires an exact successful trusted run attempt')
    names = (job_names,) if isinstance(job_names, str) else tuple(job_names)
    if not names or any(not isinstance(item, (str, re.Pattern)) or not item for item in names):
        raise ValueError('Specify the trusted emitting job names')
    jobs = records(repository, f"actions/runs/{run['id']}/attempts/{run['run_attempt']}/jobs", 'jobs', request)
    def matches(job_name, label):
        if isinstance(label, str):
            return job_name == label or job_name.endswith(' / ' + label)
        return label.fullmatch(job_name.rsplit(' / ', 1)[-1]) is not None

    emitters = [job for job in jobs if any(matches(job['name'], label) for label in names)
                and job.get('status') == 'completed' and job.get('conclusion') == 'success'
                and job.get('run_id') == run['id'] and job.get('head_sha') == run['head_sha']]
    if len(emitters) != 1:
        raise ValueError(f'Expected one successful emitting job for {name}')
    job = emitters[0]
    started, completed = timestamp(job['started_at']), timestamp(job['completed_at'])
    if completed < started:
        raise ValueError('Invalid emitting job interval')
    if artifacts is None:
        artifacts = records(repository, f"actions/runs/{run['id']}/artifacts", 'artifacts', request)
    selected = [artifact for artifact in artifacts if artifact['name'] == name
                and started <= timestamp(artifact['created_at']) <= completed]
    if len(selected) != 1:
        raise ValueError(f'Expected one exact artifact emitted by the successful job: {name}')
    artifact = selected[0]
    if (artifact.get('expired') or not DIGEST.fullmatch(artifact.get('digest', ''))
            or artifact.get('workflow_run', {}).get('id') != run['id']
            or artifact['workflow_run'].get('head_sha') != run['head_sha']):
        raise ValueError('Selected artifact differs from its successful run identity')
    return artifact
