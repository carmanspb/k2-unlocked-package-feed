"""Keep development website content separate from signed testing routes."""
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import combine_testing_website as pages


class CombineTestingWebsite(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.website = root / 'website'
        self.site = root / 'site'
        self.website.mkdir()
        self.site.mkdir()
        self.write(self.website, 'index.html',
                   '<html><head><meta name="robots" content="index">'
                   '<link rel="canonical" href="https://k2unlocked.org/">'
                   '</head><body><a href="guide.html">Guide</a></body></html>')
        self.write(self.website, 'guide.html', '<!doctype html><html><meta charset="utf-8">'
                   '<script>location.replace("index.html")</script></html>')
        self.write(self.website, 'assets/test.js', b'original script')
        self.write(self.website, '.nojekyll', b'')
        self.write(self.site, 'CNAME', 'dev.k2unlocked.org\n')
        self.write(self.site, '.nojekyll', b'')
        for channel in ('alpha', 'beta'):
            self.write(self.site, f'{channel}/v2/armv7/Packages.adb', b'signed index')
            self.write(self.site, f'{channel}/v2/armv7/example.apk', b'signed package')
            self.write(self.site, f'firmware/{channel}/latest.json', b'exact signed metadata')
            self.write(self.site, f'firmware/{channel}/latest.json.sig', b'exact signature')

    def write(self, root, relative, content):
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, bytes):
            path.write_bytes(content)
        else:
            path.write_text(content)

    def snapshot(self, root):
        return {str(path.relative_to(root)): path.read_bytes()
                for path in root.rglob('*') if path.is_file()}

    def test_combined_site_preserves_every_feed_byte_and_source_page(self):
        source = self.snapshot(self.website)
        before = self.snapshot(self.site)
        pages.combine(self.website, self.site)
        after = self.snapshot(self.site)
        self.assertEqual({name: after[name] for name in before}, before)
        self.assertEqual(self.snapshot(self.website), source)
        self.assertEqual(after['assets/test.js'], source['assets/test.js'])
        self.assertEqual(after['robots.txt'].decode(), pages.ROBOTS)
        for page in ('index.html', 'guide.html'):
            html = after[page].decode()
            self.assertEqual(html.count(pages.NOINDEX), 1)
        self.assertNotIn('content="index"', after['index.html'].decode())
        self.assertIn('href="https://k2unlocked.org/"', after['index.html'].decode())
        self.assertIn('href="guide.html"', after['index.html'].decode())
        self.assertIn('location.replace("index.html")', after['guide.html'].decode())
        self.assertFalse((self.site / 'apk').exists())
        self.assertFalse((self.site / 'firmware/latest.json').exists())

    def test_reserved_and_existing_paths_fail_before_copy(self):
        before = self.snapshot(self.site)
        for relative in ('alpha/evil', 'Beta/evil', 'apk/v2/evil', 'firmware/alpha/evil',
                         'CNAME', 'robots.txt', '.git/config'):
            with self.subTest(relative=relative):
                self.write(self.website, relative, b'unexpected')
                with self.assertRaisesRegex(ValueError, 'reserved testing Pages path'):
                    pages.combine(self.website, self.site)
                self.assertEqual(self.snapshot(self.site), before)
                path = self.website / relative
                path.unlink()
                if path.parent != self.website:
                    path.parent.rmdir()
                    if path.parent.parent != self.website:
                        path.parent.parent.rmdir()
        self.write(self.site, 'assets/existing', b'preserve')
        with self.assertRaisesRegex(ValueError, 'reserved testing Pages path'):
            pages.combine(self.website, self.site)
        self.assertEqual((self.site / 'assets/existing').read_bytes(), b'preserve')

    def test_rejects_symlink_and_existing_stable_route(self):
        (self.website / 'link').symlink_to(self.site / 'CNAME')
        with self.assertRaisesRegex(ValueError, 'Unexpected website artifact entry'):
            pages.combine(self.website, self.site)
        (self.website / 'link').unlink()
        self.write(self.site, 'firmware/latest.json', b'stable metadata')
        with self.assertRaisesRegex(ValueError, 'Unexpected testing Pages path'):
            pages.combine(self.website, self.site)
        self.assertFalse((self.site / 'index.html').exists())

    def test_workflow_build_is_secret_free_and_uses_one_exact_snapshot(self):
        workflow = (Path(__file__).resolve().parents[1]
                    / '.github/workflows/development-pages.yml').read_text()
        website, prepare = workflow.split('  prepare:', 1)
        self.assertIn('ref: develop', website)
        self.assertIn('development/site/build.py', website)
        self.assertIn('development/site/check_links.py', website)
        self.assertNotIn('secrets.', website)
        self.assertNotIn('environment:', website)
        self.assertIn('needs: website', prepare)
        self.assertIn('ref: ${{ needs.website.outputs.source-sha }}', prepare)
        self.assertIn('artifact-ids: ${{ needs.website.outputs.artifact-id }}', prepare)
        self.assertIn('python3 distribution/site/check_links.py site', prepare)
        self.assertLess(prepare.index('Stage signed testing firmware metadata'),
                        prepare.index('Combine website and testing distribution'))
        self.assertEqual(workflow.count('actions/upload-pages-artifact@'), 1)
        self.assertEqual(workflow.count('actions/deploy-pages@'), 1)
