"""Offline smoke tests. All names and IDs are fictional."""
from pathlib import Path
import json
import os
import subprocess
import sys
import tempfile
import unittest


SCRIPT = Path(__file__).resolve().parents[1] / 'scripts' / 'assets.py'


def run(*argv, data=None, success=True):
    raw = json.dumps({'ok': True, 'data': data}, ensure_ascii=False).encode() if data else b''
    with tempfile.TemporaryDirectory() as tmp:
        proc = subprocess.run([sys.executable, '-I', '-B', str(SCRIPT), *argv], input=raw,
                              capture_output=True, timeout=12, cwd=tmp,
                              env={**os.environ, 'UPDREAM_ASSETS_HOME': tmp})
        if list(Path(tmp).iterdir()):
            raise AssertionError('Unexpected files in working directory')
    result = json.loads(proc.stdout)
    if proc.stderr or proc.returncode != int(not success) or result['ok'] is not success:
        raise AssertionError((argv, proc.returncode, result.get('error', {}).get('code')))
    return result


def canvas():
    return {'project_id': '1', 'node_count': 3, 'connection_count': 2,
            'nodes': [{'id': '201', 'node_type': 'image', 'name': '海岸',
                       'prompt': '帆船驶向远方', 'generation_history': [{'prompt': 'hidden'}]},
                      {'id': '202', 'node_type': 'video', 'name': '开场'},
                      {'id': '203', 'node_type': 'text', 'name': '备注'}],
            'connections': [{'from_node_id': '201', 'to_node_id': '202', 'is_reference': True},
                            {'from_node_id': '201', 'to_node_id': '203', 'is_reference': False}]}


class PortableTests(unittest.TestCase):
    def test_demo_search_and_reference(self):
        result = run('--demo', 'search', '日落')
        self.assertTrue(result['demo'])
        self.assertEqual(result['total_cards'], 1)
        detail = run('--demo', 'show', '101')
        self.assertEqual(detail['asset_id_references'][0]['node'], '开场参考')

    def test_cli_asset_page(self):
        page = {'project_id': '1', 'assets': [{'id': '101', 'name': '帆船.png', 'type': 'image',
                                               'url': 'private', 'owner': 'private'}], 'total': 2}
        result = run('--from-cli', 'search', '帆船', '--kind', '图片', data=page)
        self.assertEqual(result['items'][0]['index_id'], 'asset-101')
        self.assertTrue(result['cli']['partial'])
        self.assertNotIn('private', str(run('--from-cli', 'show', '101', data=page)))

    def test_cli_reference_direction(self):
        a = run('--from-cli', 'show', '201', data=canvas())
        b = run('--from-cli', 'show', '202', data=canvas())
        self.assertEqual(a['reference_count'], 1)
        self.assertEqual(a['sources'][0]['usedBy'], ['202'])
        self.assertEqual(b['sources'][0]['inputs'], ['201'])
        self.assertNotIn('帆船', str(a))

    def test_cli_prompts_opt_in(self):
        self.assertEqual(run('--from-cli', 'search', '帆船', data=canvas())['total_cards'], 0)
        self.assertEqual(run('--from-cli', 'search', '帆船', '--in-text', data=canvas())['total_cards'], 1)
        a = run('--from-cli', 'show', '201', '--prompts', data=canvas())
        self.assertIn('帆船', str(a))
        self.assertNotIn('hidden', str(a))

    def test_invalid_input(self):
        bad = canvas()
        bad['connections'][0]['to_node_id'] = '999'
        self.assertEqual(run('--from-cli', 'show', '201', data=bad,
                             success=False)['error']['code'], 'CLI_FORMAT')
        self.assertEqual(run('--from-cli', 'search', '--duplicates', data=canvas(),
                             success=False)['error']['code'], 'CLI_FILTER')
        self.assertEqual(run('--from-cli', 'search', success=False)['error']['code'], 'CLI_FORMAT')

    def test_no_write_paths(self):
        for mode, code in [('--demo', 'DEMO_ONLY'), ('--from-cli', 'CLI_READ_ONLY')]:
            for args in [('sync',), ('check',), ('edit', '101', '--name', '其他.png', '--apply', 'bad'),
                         ('batch',), ('undo',), ('preview', '101')]:
                with self.subTest(mode=mode, args=args):
                    result = run(mode, *args, data=canvas(), success=False)
                    self.assertEqual(result['error']['code'], code)


if __name__ == '__main__':
    unittest.main()
