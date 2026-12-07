import json
from pathlib import Path
import tempfile
import unittest

from engine_profile import engine_overrides


class EngineProfileTests(unittest.TestCase):
    def test_auto_cpu_and_uuid_contract(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)/'profile.json'
            self.assertEqual(engine_overrides(path), {})
            path.write_text(json.dumps({'schema':1,'mode':'cpu'}))
            self.assertEqual(engine_overrides(path)['CUDA_VISIBLE_DEVICES'], '-1')
            ids = ['GPU-00000000-0000-4000-a000-000000000000','GPU-00000000-0000-4000-a000-000000000001']
            path.write_text(json.dumps({'schema':1,'mode':'cuda','devices':ids}))
            self.assertEqual(engine_overrides(path)['CUDA_VISIBLE_DEVICES'], ','.join(ids))
            path.write_text(json.dumps({'schema':1,'mode':'cuda','devices':[ids[0],ids[0]]}))
            with self.assertRaises(ValueError):
                engine_overrides(path)
