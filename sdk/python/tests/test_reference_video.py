"""SDK video queue contract, without an inference process or GPU."""
import sys
import tempfile
import unittest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from haishen import Client, ConfigurationError

class ReferenceVideoTests(unittest.TestCase):
    def client(self, supported=True):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        client=Client(exe='unused.exe',models='models',queue_dir=tmp.name)
        client.capabilities=lambda: {'capabilities':['ref2va_video'] if supported else ['ref2va']}
        return client

    def test_video_and_images_reach_worker_in_order(self):
        job=self.client().submit(prompt='test',reference=['b.png','a.png'],reference_video='motion.mp4')
        self.assertEqual(job.request['reference'],['b.png','a.png'])
        self.assertEqual(job.request['reference_video'],'motion.mp4')

    def test_old_engine_and_keyframe_combination_are_rejected(self):
        with self.assertRaises(ConfigurationError):
            self.client(False).submit(prompt='test',reference_video='motion.mp4')
        with self.assertRaises(ConfigurationError):
            self.client().submit(prompt='test',first_frame='first.png',reference_video='motion.mp4')

    def test_dmd_requires_capability_packed_weights_and_dense_attention(self):
        client = self.client()
        request = dict(prompt='test', reference=['identity.png'], reference_video='motion.mp4',
                       tara_preset='dmd', reference_image_size='max', dit='base.safetensors',
                       nvfp4='dmd.safetensors')
        with self.assertRaises(ConfigurationError):
            client.submit(**request)
        client.capabilities = lambda: {'capabilities': ['ref2va_video', 'tara_dmd']}
        with self.assertRaises(ConfigurationError):
            client.submit(**request)
        client.sparse, client.attention = None, 'bf16'
        with self.assertRaises(ConfigurationError):
            client.submit(**{**request, 'nvfp4': None})
        job = client.submit(**request)
        self.assertTrue(job.request['native_temporal'])
        self.assertEqual(job.request['tara_preset'], 'dmd')
        self.assertEqual(job.request['reference_image_size'], 'max')

if __name__=='__main__':unittest.main()
