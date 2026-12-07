"""Fixtures de contrato. Las pruebas de este módulo no ejecutan una GPU física."""
import json
from pathlib import Path
import socket
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import engine_control
from benchmarks import Benchmarks, parse_benchmark, summary
from compute_activities import ComputeActivities, inference_runners
from engine_profile import effective_profile, load_profile, normalize_selection, save_profile
from generation_metrics import GenerationMetrics
from hardware_monitor import HardwareMonitor, _gpu_rows
from linux_telemetry import _diskstats, _rates, memory_pressure
from model_advisor import advise_models
from performance_sampling import ResourceWindow
from portable_runtime import PortableError, Supervisor, atomic_json, layout
from identity_fixture382 import prepared
from studio_preferences import advanced_generation, validate_preferences

CARDS = [f'GPU-a0000000-1000-4000-a000-{index:012}' for index in range(4)]


class SelectionTests(unittest.TestCase):
    def test_auto_and_cpu_are_available_without_devices(self):
        auto = {'CUDA_VISIBLE_DEVICES': '0', 'OLLAMA_VULKAN': '1'}
        self.assertEqual(effective_profile(auto, {'mode': 'auto'})['permitted_gpu'], None)
        self.assertEqual(auto['CUDA_VISIBLE_DEVICES'], '0')
        cpu = {'CUDA_VISIBLE_DEVICES': '0', 'HIP_VISIBLE_DEVICES': '1', 'OLLAMA_VULKAN': '1'}
        self.assertEqual(effective_profile(cpu, {'mode': 'cpu'})['permitted_gpu'], [])
        self.assertEqual((cpu['CUDA_VISIBLE_DEVICES'], cpu['HIP_VISIBLE_DEVICES'], cpu['OLLAMA_VULKAN']), ('-1','-1','0'))
        self.assertEqual(cpu['OLLAMA_LLM_LIBRARY'], 'cpu')

    def test_individual_multiple_and_all_match_uuid_across_order_changes(self):
        for count in (1, 2, 3, 4):
            with self.subTest(count=count):
                cards=CARDS[:count]
                for mode, requested in (('cuda',cards[::-1]),('all',[])):
                    env={}
                    profile=effective_profile(env, {'mode':mode,'devices':requested}, discover=lambda: cards[::-1])
                    self.assertEqual(set(profile['permitted_gpu']),set(cards))
                    self.assertEqual(env['CUDA_VISIBLE_DEVICES'], ','.join(requested if requested else sorted(cards)))

    def test_mask_by_uuid_is_never_broadened(self):
        mask={'CUDA_VISIBLE_DEVICES':CARDS[1]}
        self.assertEqual(effective_profile(mask,{'mode':'all'},discover=lambda: CARDS)['permitted_gpu'],[CARDS[1]])
        for inherited in ('-1','1','',CARDS[0]):
            with self.subTest(mask=inherited), self.assertRaises(ValueError):
                effective_profile({'CUDA_VISIBLE_DEVICES':inherited},{'mode':'cuda','devices':[CARDS[1]]},discover=lambda: CARDS)

    def test_malformed_duplicate_unavailable_and_missing_driver_are_rejected(self):
        for body in ({'mode':'cuda','devices':['RTX desconocida']},{'mode':'cuda','devices':[CARDS[0],CARDS[0]]},
                     {'mode':'cpu','devices':[CARDS[0]]},{'mode':'auto','environment':{'DEMO':'prueba'}},
                     {'mode':'all','path':'otro.json'}, {'mode':'cuda','devices':[CARDS[0]],'spread':True}):
            with self.subTest(body=body), self.assertRaises(ValueError):
                normalize_selection(body)
        with self.assertRaises(ValueError):
            effective_profile({}, {'mode':'cuda','devices':[CARDS[3]]}, discover=lambda: CARDS[:3])
        with self.assertRaises(ValueError):
            effective_profile({}, {'mode':'all'}, discover=lambda: [])
        with patch('engine_profile.subprocess.run', side_effect=FileNotFoundError), self.assertRaises(ValueError):
            effective_profile({}, {'mode':'all'})

    def test_spread_is_explicit_and_only_available_for_multiple_cuda_devices(self):
        env={}
        effective_profile(env,{'mode':'all','spread':True},discover=lambda: CARDS)
        self.assertEqual(env['OLLAMA_SCHED_SPREAD'],'1')
        with self.assertRaises(ValueError):
            effective_profile({}, {'mode':'all','spread':True},discover=lambda: CARDS[:1])

    def test_projection_is_readable_by_rc3_and_detects_manual_edits(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'engine-profile.json'
            state=load_profile(path)
            wanted=normalize_selection({'mode':'all','spread':True})
            state.update(requested=wanted,applied=wanted,status='applied')
            save_profile(path,state,atomic_json,effective=effective_profile({},wanted,discover=lambda:CARDS))
            self.assertEqual(json.loads(path.read_text()),{'schema':1,'mode':'cuda','devices':CARDS})
            self.assertEqual(load_profile(path)['applied'],wanted)
            atomic_json(path,{'schema':1,'mode':'cpu'})
            self.assertEqual(load_profile(path)['requested']['mode'],'cpu')
            self.assertIsNone(load_profile(path)['applied'])

    def test_interrupted_commit_retains_last_confirmed_profile(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'engine-profile.json'
            state=load_profile(path)
            cpu=normalize_selection({'mode':'cpu'})
            save_profile(path,{**state,'status':'applying','applied':cpu},atomic_json)
            atomic_json(path,{'schema':1,'mode':'cuda','devices':CARDS[:1]})
            self.assertEqual(load_profile(path)['applied'],cpu)
            self.assertEqual(load_profile(path)['status'],'applying')

    def test_control_channel_allows_no_arbitrary_commands_or_locations(self):
        a,b=socket.socketpair(socket.AF_UNIX,socket.SOCK_SEQPACKET)
        with a,b:
            packet={'id':'a'*32,'selection':{'mode':'cpu'},'persist':True}
            engine_control.send(a,packet)
            self.assertEqual(engine_control.request(engine_control.receive(b))[1]['mode'],'cpu')
            with self.assertRaises(ValueError):
                engine_control.request({**packet,'root':'otro'})


class ActivityTests(unittest.TestCase):
    def setUp(self):
        self.app=SimpleNamespace(lock=threading.RLock(),active_job=None,jobs={},active_probe=None,
                                 downloads=SimpleNamespace(active=None),runtime_cache=(0,None),
                                 runtime_lock=threading.Lock(),hardware=HardwareMonitor())
        self.calls=[]
        channel=SimpleNamespace(change=self.change,close=lambda:None)
        self.activity=ComputeActivities(self.app,channel=channel)

    def change(self, selection, **kwargs):
        self.calls.append(selection)
        return {'ok':True,'status':'applied'}

    def wait_until(self, check):
        until=time.monotonic()+2
        while time.monotonic()<until:
            if check():return
            time.sleep(.02)
        self.fail('La operación no comunicó el estado esperado.')

    def test_active_inference_waits_and_prevents_a_concurrent_restart(self):
        self.app.hardware._cached = {'gpus': [{'id':'motor anterior'}]}
        self.app.runtime_cache = (10, {'engine':'anterior'})
        self.app.jobs['task']=SimpleNamespace(done=False)
        self.app.active_job='task'
        self.activity.start({'selection':{'mode':'cpu'}})
        self.wait_until(lambda: self.activity.status()['operation']['phase']=='waiting')
        with self.assertRaises(ValueError):
            self.activity.start({'selection':{'mode':'auto'}})
        self.assertFalse(self.calls)
        with self.app.lock:
            self.app.jobs['task'].done=True
        self.wait_until(lambda:self.activity.status()['operation']['done'])
        self.assertEqual(self.calls[0]['mode'],'cpu')
        self.assertIsNone(self.app.hardware._cached)
        self.assertEqual(self.app.runtime_cache, (0,None))

    def test_downloading_change_cancelled_without_calling_supervisor(self):
        self.app.downloads.active='download'
        change=self.activity.start({'selection':{'mode':'cpu'}})
        self.wait_until(lambda:self.activity.status()['operation']['phase']=='waiting')
        self.activity.cancel(change['id'])
        self.wait_until(lambda:self.activity.status()['operation']['done'])
        self.assertEqual(self.activity.status()['operation']['phase'],'cancelled')
        self.assertFalse(self.calls)

    def test_terminal_catalogue_lease_blocks_restart_reservation(self):
        with tempfile.TemporaryDirectory() as tmp:
            with engine_control.engine_activity(Path(tmp),exclusive=False):
                with self.assertRaisesRegex(ValueError,'modelos en terminal'):
                    with engine_control.engine_activity(Path(tmp),exclusive=True):
                        self.fail('El bloqueo exclusivo entró mientras había un lector.')


class RecoveryTests(unittest.TestCase):
    def test_failed_engine_can_restore_confirmed_profile_and_legacy_projection(self):
        with tempfile.TemporaryDirectory() as area:
            root = Path(area) / 'Ollama-Studio'
            prepared(root)
            supervisor = Supervisor(layout(root))
            old = normalize_selection({'mode': 'cpu'})
            wanted = normalize_selection({'mode': 'cuda', 'devices': [CARDS[0]]})
            projection = {'selection': old, 'mode': 'cpu', 'permitted_gpu': []}
            supervisor.record.update(compute_profile=projection, ollama_url='http://127.0.0.1:21450')
            save_profile(supervisor.profile_file, {'schema': 2, 'requested': old, 'applied': old, 'status': 'applied',
                         'operation': None, 'error': None}, atomic_json, effective=projection)

            def start(port, *, selection, strict):
                self.assertTrue(strict)
                if selection == wanted:
                    raise PortableError('Fallo controlado del motor.')
                self.assertEqual(selection, old)
                supervisor.record.update(compute_profile=projection, ollama_url=f'http://127.0.0.1:{port}')
                return port

            with (patch('portable_runtime.installed_ollama', return_value=True),
                  patch('portable_runtime.effective_profile'),
                  patch.object(supervisor, 'stop_engine'),
                  patch.object(supervisor, 'start_ollama', side_effect=start) as boot):
                result = supervisor.change_engine('c'*32, wanted, persist=True, default_port=21450)
            self.assertEqual(result['status'], 'recovered')
            self.assertEqual(boot.call_count, 2)
            persisted = load_profile(supervisor.profile_file)
            self.assertEqual(persisted['requested'], wanted)
            self.assertEqual(persisted['applied'], old)
            self.assertEqual(json.loads(supervisor.profile_file.read_text())['mode'], 'cpu')

    def test_receipts_ignore_corrupt_or_special_files(self):
        with tempfile.TemporaryDirectory() as area:
            store = Benchmarks(SimpleNamespace(state_dir=area))
            receipt = {'id': 'a'*32, 'created_at': 100, 'model': 'modelo', 'digest': 'digest',
                       'status': 'completed', 'summary': [], 'rows': []}
            store._save(receipt)
            (store.root/('b'*32 + '.json')).write_text('{"id": []}')
            (store.root/('d'*32 + '.json')).symlink_to(store.root/(receipt['id']+'.json'))
            self.assertEqual([item['id'] for item in store.list()], [receipt['id']])
            self.assertEqual(store.load(receipt['id']), receipt)
            for key in ('b'*32, 'd'*32):
                with self.assertRaises(ValueError):
                    store.load(key)


class MeasurementsTests(unittest.TestCase):
    def test_short_response_records_final_gpu_attribution_without_refreshing_global_sensors(self):
        card = {'id': CARDS[0], 'uuid': CARDS[0], 'name': 'GPU de prueba', 'source': 'nvidia-smi'}
        monitor = HardwareMonitor(clock=lambda:2)
        monitor._cached = {'gpus': [card]}

        def collect(gpus, _ownership):
            gpus[0]['attribution'] = {'processes':[{'pid':1}], 'own_vram_mib':240}
            return [{'role':'worker', 'pss':4096, 'rss':8192}]

        app = SimpleNamespace(compute=SimpleNamespace(paths={}, engine=lambda:{'profile':{'mode':'cuda'}}),
                              hardware=monitor, preferences=lambda:{})
        watch = ResourceWindow(app)
        watch.record({'sampled_at':1, 'gpus':[{**card, 'temp':65}]})
        with patch.object(monitor, '_attribute', side_effect=collect), patch.object(monitor, 'sample') as global_sample:
            watch.finish()
            global_sample.assert_not_called()
        gpu = watch.summary()['gpu_observed'][0]
        self.assertEqual((gpu['runner_observed'], gpu['vram_peak_mib'], gpu['temperature_peak_c']), (True, 240, 65))
        self.assertEqual(watch.summary()['ollama_pss_peak_bytes'], 4096)
        self.assertNotIn('attribution', card)

    def test_two_identically_named_cards_maintain_different_identities(self):
        rows='\n'.join(f'{i}, {card}, GeForce, 8192, 512, 7680, 0, N/A, 580.82, 00000000:0{i}:00.0' for i,card in enumerate(CARDS[:2]))
        gpus,error=_gpu_rows(rows)
        self.assertIsNone(error)
        self.assertEqual([g['uuid'] for g in gpus],CARDS[:2])
        self.assertEqual(gpus[0]['util'],0)
        self.assertIsNone(gpus[0]['temp'])
        self.assertNotEqual(gpus[0]['pci_bus_id'],gpus[1]['pci_bus_id'])

    def test_probe_attributes_only_processes_with_current_start_identity(self):
        record={'pid':90,'start_ticks':'1'}
        other={'pid':91,'start_ticks':'9'}
        metrics=HardwareMonitor(identity=lambda identity:identity==record,
                                locate_command=lambda name:'/fixture/nvidia-smi')
        probe = {'pid':93,'start_ticks':'11'}
        metrics.identity = lambda identity: identity in (record,probe)
        metrics._nvidia_query=lambda *args: SimpleNamespace(returncode=0,stdout=f'{CARDS[0]},90,256\n{CARDS[0]},91,512\n{CARDS[0]},92,1024\n{CARDS[0]},93,24\n')
        gpu={'source':'nvidia-smi','uuid':CARDS[0]}
        engine = [{'identity':record},{'identity':other},{'identity':probe}]
        command = {90:[b'llama-server',b'--model',b'pesos'],91:[b'ollama',b'runner',b'--model=pesos'],
                   93:[b'llama-server',b'--list-devices']}
        with patch('compute_activities._command_arguments',side_effect=lambda entry:command[entry['pid']]):
            runners = inference_runners(engine)
        self.assertEqual(runners, engine[:2])
        metrics._attribute([gpu],{'engine':engine,'runners':runners})
        self.assertEqual(gpu['attribution']['own_vram_mib'],256)
        self.assertEqual(gpu['attribution']['other_compute_processes'],1)
        self.assertIsNone(gpu['attribution']['compute_activity'])

    def test_block_io_uses_sectors_of_512_bytes_and_pressure_separate(self):
        a=_diskstats('8 0 dev 1 0 10 0 2 0 20 0 0 100 120')['8:0']
        b=_diskstats('8 0 dev 3 0 14 0 8 0 30 0 0 300 320')['8:0']
        self.assertEqual(_rates(b,a,2),{'read_ops_s':1,'write_ops_s':3,'read_bytes_s':1024,'write_bytes_s':2560,'busy_percent':10})
        self.assertEqual(memory_pressure('some avg10=2.15 avg60=3.0\nfull avg10=0.00'),{'some':2.15,'full':0})

    def test_estimate_uses_selected_card_instead_of_biggest_detected(self):
        gpus=[{'name':'igual','uuid':CARDS[0],'total':8192,'free':7168},
              {'name':'igual','uuid':CARDS[1],'total':16384,'free':14000}]
        value={'gpus':gpus, 'engine':{'profile':{'mode':'cuda','permitted_gpu':[CARDS[0]]}}}
        models,profile=advise_models([{'name':'modelo','size':4*1024**3}],value)
        self.assertEqual(profile['vram_gib'],8)
        self.assertEqual([x['device_id'] for x in models[0]['gpu_recommendations']],[CARDS[0]])

    def test_statistics_and_staged_durations_are_measured_separately(self):
        result={'done':True,'load_duration':10**9,'prompt_eval_count':200,'prompt_eval_duration':2*10**9,
                'eval_count':20,'eval_duration':100_000_000,'total_duration':4*10**9}
        client=SimpleNamespace(stream_chat=lambda *args: iter([{'message':{'content':'listo'}},result]))
        metrics=GenerationMetrics(client)
        list(metrics.stream_chat({},threading.Event()))
        self.assertEqual(metrics.calls[0]['load_ms'],1000)
        self.assertEqual(metrics.calls[0]['prefill_tps'],100)
        self.assertEqual(metrics.calls[0]['decode_tps'],200)
        rows=[{'profile_index':0,'mode':'warm','valid':True,'first_text_ms':value,'decode_tps':40} for value in range(1,21)]
        self.assertIsNone(summary(rows[:10])[0]['first_p95_ms'])
        self.assertEqual(summary(rows)[0]['first_p95_ms'],19)

    def test_validates_benchmark_and_advanced_transport_without_unbounded_work(self):
        params=parse_benchmark({'model':'local:demo','prompt':'Prueba','profiles':[{'mode':'cpu'}]})
        self.assertEqual(params['options']['seed'],42)
        for patch in ({'repetitions':21},{'output':5120},{'path':'otro'},{'temperature':float('nan')},
                      {'profiles':[{'mode':'cpu'},{'mode':'cpu'}]}):
            with self.subTest(patch=patch),self.assertRaises(ValueError):
                parse_benchmark({'model':'local:demo','prompt':'Prueba',**patch})
        self.assertEqual(advanced_generation({'top_p':.5,'seed':12}),{'top_p':.5,'seed':12})
        self.assertEqual(validate_preferences({'monitor_interval':0,'monitor_history':False}),
                         {'monitor_interval':0,'monitor_history':False})
