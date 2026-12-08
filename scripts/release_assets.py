"""Identify standalone web downloads superseded by the K2 package payload."""

_DUPLICATE_WEB_ZIPS = {
    'carmanspb/k2-unlocked-fluidd': 'fluidd.zip',
    'carmanspb/k2-unlocked-mainsail': 'mainsail.zip',
}


def redundant_web_asset(repository, name):
    return repository in _DUPLICATE_WEB_ZIPS and _DUPLICATE_WEB_ZIPS[repository] == name


def retained_web_assets(repository, assets):
    return {name: checksum for name, checksum in assets.items()
            if not redundant_web_asset(repository, name)}
