import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from engine_profile import apply_profile, validate_available


class ComputeProfileTests(unittest.TestCase):
    def test_auto_and_explicit_profiles_have_distinct_filter_rules(self):
        with tempfile.TemporaryDirectory() as location:
            path=Path(location)/'perfil.json'
            profile=apply_profile({'CUDA_VISIBLE_DEVICES':'GPU-asignada','HIP_VISIBLE_DEVICES':'0'},path)
            self.assertEqual(profile['source'],'environment')
            self.assertEqual(profile['filters']['HIP_VISIBLE_DEVICES'],'0')
            path.write_text('{"schema":1,"mode":"cpu"}')
            env={'GPU_DEVICE_ORDINAL':'4','OLLAMA_VULKAN':'1'}
            profile=apply_profile(env,path)
            self.assertEqual(profile['mode'],'cpu')
            self.assertEqual(env['OLLAMA_VULKAN'],'0')
            self.assertNotIn('GPU_DEVICE_ORDINAL',env)

    def test_available_and_absent_uuid_are_distinguished(self):
        card='GPU-00000000-0000-4000-a000-000000000010'
        with tempfile.TemporaryDirectory() as location:
            path=Path(location)/'perfil.json'
            path.write_text(json.dumps({'schema':1,'mode':'cuda','devices':[card]}))
            profile=apply_profile({},path)
            with patch('engine_profile.subprocess.run',return_value=subprocess.CompletedProcess([],0,card+'\n','')):
                validate_available(profile)
            with patch('engine_profile.subprocess.run',return_value=subprocess.CompletedProcess([],0,'','')):
                with self.assertRaisesRegex(ValueError,'no muestra'):
                    validate_available(profile)
