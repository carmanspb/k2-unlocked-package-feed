"""Add generated development website files without replacing signed feed assets."""
import argparse
from pathlib import Path
import re
import shutil

RESERVED = {'alpha', 'beta', 'apk', 'firmware', 'cname', 'robots.txt'}
ROBOTS = 'User-agent: *\nDisallow: /alpha/\nDisallow: /beta/\nDisallow: /firmware/\n'
NOINDEX = '<meta name="robots" content="noindex, nofollow">'
HEAD = re.compile(r'<head(?:\s[^>]*)?>', re.IGNORECASE)
HTML = re.compile(r'<html(?:\s[^>]*)?>', re.IGNORECASE)
ROBOTS_META = re.compile(r"""<meta\b[^>]*\bname\s*=\s*(?:"robots"|'robots'|robots(?=[\s/>]))[^>]*>""",
                        re.IGNORECASE)


def check_destination(site):
    if site.is_symlink() or not site.is_dir():
        raise ValueError('Expected the staged testing distribution directory')
    cname = site / 'CNAME'
    marker = site / '.nojekyll'
    if (cname.is_symlink() or not cname.is_file() or cname.read_text().strip() != 'dev.k2unlocked.org'
            or marker.is_symlink() or not marker.is_file()):
        raise ValueError('Testing Pages domain or no-Jekyll marker is missing')
    for path in ('apk', 'firmware/latest.json', 'firmware/latest.json.sig', 'robots.txt'):
        if (site / path).exists() or (site / path).is_symlink():
            raise ValueError(f'Unexpected testing Pages path: {path}')


def noindex_page(path):
    text = ROBOTS_META.sub('', path.read_text(encoding='utf-8'))
    match = HEAD.search(text) or HTML.search(text)
    if not match:
        raise ValueError(f'Generated page has no HTML head: {path.name}')
    return text[:match.end()] + '\n' + NOINDEX + text[match.end():]


def validate_website(website, site):
    if website.is_symlink() or not website.is_dir() or not (website / 'index.html').is_file():
        raise ValueError('Expected a generated website with index.html')
    for path in website.rglob('*'):
        relative = path.relative_to(website)
        if path.is_symlink() or not (path.is_file() or path.is_dir()):
            raise ValueError(f'Unexpected website artifact entry: {relative}')
        if relative.as_posix() == '.nojekyll' and path.is_file() and path.stat().st_size == 0:
            continue
        if (relative.parts[0].casefold() in RESERVED or any(part.startswith('.') for part in relative.parts)
                or (site / relative.parts[0]).exists() or (site / relative.parts[0]).is_symlink()):
            raise ValueError(f'Website conflicts with a reserved testing Pages path: {relative}')


def combine(website, site):
    check_destination(site)
    validate_website(website, site)
    for source in website.iterdir():
        if source.name == '.nojekyll':
            continue
        target = site / source.name
        if source.is_dir():
            shutil.copytree(source, target)
        else:
            shutil.copy2(source, target)
    for source in website.rglob('*.html'):
        target = site / source.relative_to(website)
        target.write_text(noindex_page(target), encoding='utf-8')
    with (site / 'robots.txt').open('x', encoding='utf-8') as robots:
        robots.write(ROBOTS)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('website', type=Path)
    parser.add_argument('site', type=Path)
    args = parser.parse_args()
    combine(args.website, args.site)
