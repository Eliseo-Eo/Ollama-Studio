"""Host-metric fixtures: no real GPU, driver installation, or Ollama needed."""
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import subprocess
import tempfile
import threading
from types import SimpleNamespace
import unittest

from hardware_monitor import HardwareMonitor, GPU_QUERY, NVIDIA_EXTRAS
from model_advisor import advise_models, equipment_profile, recommendation


GIB = 1024 ** 3
CSV = '0, GPU-example, NVIDIA GeForce RTX 4060 Ti, 8192, 1024, 7168, 12.5, 47.5, 580.82\n'
MEMORY = '''MemTotal:       16384000 kB
MemFree:            1024 kB
MemAvailable:    8192000 kB
Buffers:         1000000 kB
Cached:          6000000 kB
SwapTotal:       2097152 kB
SwapFree:        1572864 kB
'''


class Clock:
    def __init__(self):
        self.value = 100.0

    def __call__(self):
        return self.value

    def advance(self, seconds=2.1):
        self.value += seconds


class HardwareTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.proc = Path(self.temp.name) / 'proc'
        self.proc.mkdir()
        self.drm = Path(self.temp.name) / 'drm'
        self.drm.mkdir()
        self.clock = Clock()
        self.calls = []
        self.output = CSV
        self.pci_output = ''
        self.cpu('100 0 50 800 50 0 0 0 90 0')
        (self.proc / 'meminfo').write_text(MEMORY, encoding='utf-8')
        (self.proc / 'cpuinfo').write_text('processor : 0\nmodel name : Procesador de prueba\nprocessor : 1\n', encoding='utf-8')
        self.monitor = self.make_monitor()

    def cpu(self, values):
        (self.proc / 'stat').write_text('cpu ' + values + '\ncpu0 50 0 25 400 25\ncpu1 50 0 25 400 25\nintr 0\n', encoding='utf-8')

    def fake_run(self, argv, **kwargs):
        self.calls.append((argv, kwargs))
        output = self.pci_output if argv[0].endswith('lspci') else self.output
        return SimpleNamespace(returncode=0, stdout=output, stderr='')

    def make_monitor(self, **kwargs):
        values = {'run_command': self.fake_run,
                  'locate_command': lambda name: '/fixture/nvidia-smi' if name == 'nvidia-smi' else None,
                  'drm_root': self.drm, 'clock': self.clock, 'monotonic': self.clock}
        values.update(kwargs)
        return HardwareMonitor(self.proc, **values)

    def drm_device(self, card='card0', *, vendor='1002', device_id='73df', bus='0000:03:00.0', driver='amdgpu', values=None):
        device = Path(self.temp.name) / 'devices' / bus
        device.mkdir(parents=True, exist_ok=True)
        for name, value in {'vendor': '0x' + vendor, 'device': '0x' + device_id,
                            'uevent': f'DRIVER={driver}\nPCI_SLOT_NAME={bus}\n', **(values or {})}.items():
            destination = device / name
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_text(str(value), encoding='utf-8')
        (self.drm / card).mkdir()
        (self.drm / card / 'device').symlink_to(device, target_is_directory=True)
        return device

    def test_first_cpu_sample_is_unknown_then_delta_excludes_guest_double_count(self):
        first = self.monitor.sample()
        self.assertIsNone(first['cpu']['percent'])
        self.assertTrue(first['sampling'])
        self.assertEqual(first['cpu']['cores'], 2)
        self.assertEqual(first['cpu']['name'], 'Procesador de prueba')
        self.cpu('160 0 90 850 100 0 0 0 160 0')
        self.clock.advance()
        second = self.monitor.sample()
        self.assertEqual(second['cpu']['percent'], 50.0)
        self.assertFalse(second['sampling'])
        self.assertEqual(second['sampled_at'], self.clock())

    def test_ram_uses_available_not_memfree_or_process_memory(self):
        sample = self.monitor.sample()
        self.assertEqual(sample['ram'], {'total': 16384000 * 1024, 'available': 8192000 * 1024,
                                         'used': 8192000 * 1024, 'percent': 50.0,
                                         'free': 1024 * 1024, 'pressure_avg10': {}})
        self.assertEqual(sample['swap'], {'total': 2097152 * 1024, 'used': 524288 * 1024})

    def test_missing_available_does_not_count_reclaimable_cache_as_used(self):
        (self.proc / 'meminfo').write_text('MemTotal: 8192 kB\nMemFree: 1024 kB\nCached: 6000 kB\nSwapTotal: 0 kB\nSwapFree: 0 kB\n')
        sample = self.monitor.sample()
        self.assertIsNone(sample['ram']['used'])
        self.assertIsNone(sample['ram']['percent'])
        self.assertIn('MemAvailable', sample['ram']['error'])
        self.assertEqual(sample['swap'], {'total': 0, 'used': 0})

    def test_gpu_csv_retains_units_real_names_and_decimal_metrics(self):
        self.output = '0, GPU-example, "NVIDIA Model, Test", 8192.5, 1024.25, 7168.25, 12.5, 47.5, 580.82\n'
        gpu = self.monitor.sample()['gpus'][0]
        expected = {'index': 0, 'uuid': 'GPU-example', 'name': 'NVIDIA Model, Test',
                    'total': 8192.5, 'used': 1024.25, 'free': 7168.25,
                    'util': 12.5, 'temp': 47.5, 'driver': '580.82'}
        self.assertEqual({key: gpu[key] for key in expected}, expected)
        self.assertEqual(gpu['vendor'], 'NVIDIA')
        self.assertEqual(gpu['measurement_status'], 'measured')
        argv, options = self.calls[0]
        self.assertIn('--query-gpu=' + GPU_QUERY + ',' + ','.join(NVIDIA_EXTRAS), argv)
        self.assertIn('--format=csv,noheader,nounits', argv)
        self.assertEqual(options['timeout'], 3)
        self.assertFalse(options.get('shell', False))

    def test_gpu_nan_infinity_not_available_are_null_and_valid_json(self):
        self.output = '0, GPU-example, NVIDIA GeForce RTX 5080, NaN, inf, N/A, [Not Supported], [N/A], N/A\n'
        sample = self.monitor.sample()
        gpu = sample['gpus'][0]
        for key in ('total', 'used', 'free', 'util', 'temp'):
            self.assertIsNone(gpu[key])
        self.assertNotIn('driver', gpu)
        json.dumps(sample, allow_nan=False)

    def test_gpu_malformed_rows_do_not_hide_valid_gpu(self):
        self.output = 'invalid,row\n' + CSV
        sample = self.monitor.sample()
        self.assertEqual(len(sample['gpus']), 1)
        self.assertIn('filas', sample['gpu_error'])

    def test_no_nvidia_smi_keeps_cpu_and_ram_available(self):
        monitor = self.make_monitor(locate_command=lambda name: None)
        sample = monitor.sample()
        self.assertEqual(sample['gpus'], [])
        self.assertIn('no está disponible', sample['gpu_error'])
        self.assertEqual(sample['ram']['percent'], 50.0)
        self.assertEqual(self.calls, [])

    def test_gpu_timeout_and_driver_error_are_reported_without_raising(self):
        def timeout(argv, **kwargs):
            raise subprocess.TimeoutExpired(argv, kwargs['timeout'])
        sample = self.make_monitor(run_command=timeout).sample()
        self.assertIn('3 segundos', sample['gpu_error'])
        broken = lambda argv, **kwargs: SimpleNamespace(returncode=9, stdout='', stderr='Driver not loaded')
        sample = self.make_monitor(run_command=broken).sample()
        self.assertIn('Driver not loaded', sample['gpu_error'])
        self.assertEqual(sample['gpus'], [])

    def test_missing_proc_does_not_invent_cpu_or_memory_usage(self):
        (self.proc / 'stat').unlink()
        (self.proc / 'meminfo').unlink()
        sample = self.monitor.sample()
        self.assertIsNone(sample['cpu']['percent'])
        self.assertFalse(sample['sampling'])
        self.assertIsNone(sample['ram']['total'])
        self.assertIsNone(sample['ram']['used'])
        self.assertIsNone(sample['swap']['used'])
        self.assertEqual(len(sample['gpus']), 1)

    def test_cpu_counter_reset_or_unchanged_counter_waits_for_new_delta(self):
        self.monitor.sample()
        self.cpu('10 0 0 40 0 0 0 0')
        self.clock.advance()
        self.assertIsNone(self.monitor.sample()['cpu']['percent'])
        self.cpu('40 0 0 60 0 0 0 0')
        self.clock.advance()
        self.assertEqual(self.monitor.sample()['cpu']['percent'], 60.0)
        self.clock.advance()
        self.assertIsNone(self.monitor.sample()['cpu']['percent'])

    def test_cached_snapshot_is_independent_and_avoids_extra_gpu_queries(self):
        first = self.monitor.sample()
        first['cpu']['cores'] = 999
        first['gpus'][0]['total'] = 0
        self.clock.advance(.5)
        cached = self.monitor.sample()
        self.assertEqual(cached['cpu']['cores'], 2)
        self.assertEqual(cached['gpus'][0]['total'], 8192)
        self.assertEqual(cached['sampled_at'], 100.0)
        self.assertEqual(len(self.calls), 1)

    def test_concurrent_requests_share_one_bounded_gpu_query(self):
        entered, release = threading.Event(), threading.Event()
        def delayed(argv, **kwargs):
            entered.set()
            self.assertTrue(release.wait(1), 'test synchronization failed')
            return self.fake_run(argv, **kwargs)
        monitor = self.make_monitor(run_command=delayed)
        with ThreadPoolExecutor(max_workers=6) as pool:
            pending = [pool.submit(monitor.sample) for _ in range(6)]
            self.assertTrue(entered.wait(1))
            release.set()
            results = [future.result(timeout=2) for future in pending]
        self.assertEqual(len(self.calls), 1)
        self.assertTrue(all(result['gpus'][0]['total'] == 8192 for result in results))
        self.assertIsNot(results[0]['cpu'], results[1]['cpu'])

    def test_cpu_load_averages_are_task_counts_independent_of_percent(self):
        (self.proc / 'loadavg').write_text('2.50 3.25 8.00 3/200 1245\n')
        sample = self.monitor.sample()
        self.assertEqual([sample['cpu'][field] for field in ('load1', 'load5', 'load15')], [2.5, 3.25, 8])
        self.assertIsNone(sample['cpu']['percent'])
        self.assertEqual(sample['cpu']['cores'], 2)
        self.cpu('160 0 90 850 100 0 0 0')
        self.clock.advance()
        (self.proc / 'loadavg').write_text('NaN inf -1 3/200 1245\n')
        sample = self.monitor.sample()
        self.assertEqual(sample['cpu']['percent'], 50)
        self.assertTrue(all(sample['cpu'][field] is None for field in ('load1', 'load5', 'load15')))
        json.dumps(sample, allow_nan=False)

    def test_missing_load_file_does_not_use_host_load_or_fake_zero(self):
        sample = self.monitor.sample()
        self.assertTrue(all(sample['cpu'][field] is None for field in ('load1', 'load5', 'load15')))

    def test_amd_sysfs_reports_vram_bytes_as_mib_and_real_sensor_values(self):
        self.drm_device(values={'mem_info_vram_total': 16 * GIB, 'mem_info_vram_used': 2 * GIB,
                                'mem_info_gtt_total': 100 * GIB, 'gpu_busy_percent': '0',
                                'hwmon/hwmon7/temp1_input': '48500'})
        sample = self.make_monitor(locate_command=lambda name: None).sample()
        gpu = sample['gpus'][0]
        self.assertEqual((gpu['total'], gpu['used'], gpu['free']), (16384, 2048, 14336))
        self.assertTrue(gpu['free_derived'])
        self.assertEqual((gpu['util'], gpu['temp']), (0, 48.5))
        self.assertEqual(gpu['vendor'], 'AMD')
        self.assertEqual(gpu['driver'], 'amdgpu')
        self.assertIn('1002:73df', gpu['name'])
        self.assertEqual(gpu['memory_type'], 'reported_vram')
        self.assertEqual(gpu['measurement_status'], 'measured')
        self.assertEqual(gpu['source'], 'sysfs')
        self.assertNotIn('gpu_error', sample)
        self.assertEqual(self.calls, [])

    def test_intel_identified_without_converting_shared_system_ram_to_vram(self):
        self.drm_device(vendor='8086', device_id='46a6', driver='i915',
                        values={'mem_info_gtt_total': 16 * GIB, 'gpu_busy_percent': '75'})
        sample = self.make_monitor(locate_command=lambda name: None).sample()
        gpu = sample['gpus'][0]
        self.assertEqual(gpu['vendor'], 'Intel')
        self.assertEqual(gpu['memory_type'], 'shared_or_unknown')
        self.assertIsNotNone(sample['ram']['total'])
        self.assertTrue(all(gpu[field] is None for field in ('total', 'used', 'free', 'util', 'temp')))
        self.assertTrue(gpu['identified'])
        self.assertEqual(gpu['measurement_status'], 'unknown')
        self.assertEqual(gpu['metrics_available'], [])
        self.assertIn('no se cuenta como VRAM', gpu['memory_note'])

    def test_amd_invalid_or_oversized_sensor_values_stay_unknown(self):
        device = self.drm_device(values={'mem_info_vram_total': 8 * GIB, 'mem_info_vram_used': 9 * GIB,
                                          'mem_info_vram_free': 10 * GIB, 'gpu_busy_percent': '101',
                                          'hwmon/hwmon0/temp1_input': 'NaN'})
        monitor = self.make_monitor(locate_command=lambda name: None)
        gpu = monitor.sample()['gpus'][0]
        self.assertEqual(gpu['total'], 8192)
        self.assertTrue(all(gpu[field] is None for field in ('used', 'free', 'util', 'temp')))
        self.assertEqual(gpu['measurement_status'], 'partial')
        self.assertEqual(gpu['metrics_available'], ['total'])
        (device / 'mem_info_vram_total').write_text('1' * 4097)
        self.clock.advance()
        gpu = monitor.sample()['gpus'][0]
        self.assertIsNone(gpu['total'])
        self.assertEqual(gpu['measurement_status'], 'unknown')
        json.dumps(gpu, allow_nan=False)

    def test_amd_explicit_free_counter_is_used_when_valid(self):
        self.drm_device(values={'mem_info_vram_total': 8 * GIB, 'mem_info_vram_used': 2 * GIB,
                                'mem_info_vram_free': 5 * GIB})
        gpu = self.make_monitor(locate_command=lambda name: None).sample()['gpus'][0]
        self.assertEqual(gpu['free'], 5120)
        self.assertNotIn('free_derived', gpu)

    def test_local_pci_names_are_cached_bounded_and_do_not_make_network_queries(self):
        self.drm_device()
        self.pci_output = ('0000:03:00.0 Display controller [0380]: Advanced Micro Devices, Inc. [AMD/ATI] '
                           'Navi 22 [Radeon RX 6700 XT] [1002:73df] (rev c1)\n'
                           '0000:03:00.1 Audio device [0403]: AMD Audio [1002:ab28]\n')
        monitor = self.make_monitor(locate_command=lambda name: '/fixture/lspci' if name == 'lspci' else None)
        first = monitor.sample()
        self.assertEqual(len(first['gpus']), 1)
        self.assertIn('Radeon RX 6700 XT', first['gpus'][0]['name'])
        self.assertEqual(first['gpus'][0]['pci_bus_id'], '0000:03:00.0')
        self.assertEqual(self.calls[0][0], ['/fixture/lspci', '-D', '-nn'])
        self.assertEqual(self.calls[0][1]['timeout'], 2)
        self.assertFalse(self.calls[0][1].get('shell', False))
        self.clock.advance()
        monitor.sample()
        self.assertEqual(len(self.calls), 1)

    def test_pci_only_identification_does_not_claim_a_driver_or_telemetry(self):
        self.pci_output = '0000:00:02.0 VGA compatible controller [0300]: Intel Corporation Graphics [8086:46a6] (rev 0c)\n'
        sample = self.make_monitor(locate_command=lambda name: '/fixture/lspci' if name == 'lspci' else None).sample()
        gpu = sample['gpus'][0]
        self.assertEqual(gpu['name'], 'Intel Corporation Graphics')
        self.assertEqual(gpu['source'], 'pci')
        self.assertEqual(gpu['measurement_status'], 'unknown')
        self.assertNotIn('driver', gpu)
        self.assertIsNone(gpu['total'])

    def test_pci_timeout_keeps_sysfs_identification_and_real_measurements(self):
        self.drm_device(values={'mem_info_vram_total': 8 * GIB, 'mem_info_vram_used': 0})
        def timeout(argv, **kwargs):
            raise subprocess.TimeoutExpired(argv, kwargs['timeout'])
        sample = self.make_monitor(run_command=timeout, locate_command=lambda name: '/fixture/lspci' if name == 'lspci' else None).sample()
        self.assertIn('1002:73df', sample['gpus'][0]['name'])
        self.assertEqual(sample['gpus'][0]['free'], 8192)
        self.assertNotIn('gpu_error', sample)

    def test_nvidia_drm_and_pci_merge_with_smi_by_normalized_bus(self):
        self.output = CSV.rstrip() + ', 00000000:01:00.0\n'
        self.drm_device(vendor='10de', device_id='2803', driver='nvidia', bus='0000:01:00.0')
        self.drm_device('card1', bus='0000:03:00.0', values={'mem_info_vram_total': 16 * GIB})
        self.pci_output = ('0000:01:00.0 VGA compatible controller [0300]: NVIDIA Corporation RTX 4060 Ti [10de:2803]\n'
                           '0000:03:00.0 Display controller [0380]: AMD Radeon [1002:73df]\n')
        sample = self.make_monitor(locate_command=lambda name: '/fixture/' + name).sample()
        self.assertEqual(len(sample['gpus']), 2)
        nvidia, amd = sample['gpus']
        self.assertEqual(nvidia['vendor'], 'NVIDIA')
        self.assertEqual(nvidia['pci_bus_id'], '0000:01:00.0')
        self.assertEqual(nvidia['device_id'], '2803')
        self.assertEqual(nvidia['kernel_driver'], 'nvidia')
        self.assertEqual(nvidia['driver'], '580.82')
        self.assertEqual(nvidia['total'], 8192)
        self.assertEqual(nvidia['source'], 'nvidia-smi')
        self.assertEqual(amd['vendor'], 'AMD')

    def test_nvidia_legacy_output_does_not_duplicate_unknown_pci_join(self):
        self.drm_device(vendor='10de', device_id='2803', driver='nvidia')
        sample = self.monitor.sample()
        self.assertEqual(len(sample['gpus']), 1)
        self.assertEqual(sample['gpus'][0]['total'], 8192)

    def test_no_nvidia_smi_still_identifies_nvidia_but_does_not_invent_usage(self):
        self.drm_device(vendor='10de', device_id='2182', driver='nouveau')
        sample = self.make_monitor(locate_command=lambda name: None).sample()
        gpu = sample['gpus'][0]
        self.assertEqual(gpu['vendor'], 'NVIDIA')
        self.assertEqual(gpu['kernel_driver'], 'nouveau')
        self.assertEqual(gpu['measurement_status'], 'unknown')
        self.assertIsNone(gpu['total'])
        self.assertIn('nvidia-smi', sample['gpu_error'])

    def test_drm_aliases_and_connectors_do_not_count_as_separate_gpus(self):
        device = self.drm_device()
        for alias in ('card1', 'card0-HDMI-A-1', 'renderD128'):
            (self.drm / alias).mkdir()
            (self.drm / alias / 'device').symlink_to(device, target_is_directory=True)
        sample = self.make_monitor(locate_command=lambda name: None).sample()
        self.assertEqual(len(sample['gpus']), 1)

    def test_unknown_vendor_retains_pci_identity_and_unknown_metrics(self):
        self.drm_device(vendor='1234', device_id='abcd', driver='virtual_gpu')
        gpu = self.make_monitor(locate_command=lambda name: None).sample()['gpus'][0]
        self.assertEqual(gpu['name'], 'GPU PCI [1234:abcd]')
        self.assertEqual(gpu['device_id'], 'abcd')
        self.assertEqual(gpu['measurement_status'], 'unknown')
        self.assertEqual(gpu['memory_type'], 'unknown')


class AdvisorTests(unittest.TestCase):
    def test_identified_intel_keeps_unknown_capacity_without_using_system_ram(self):
        runtime = {'gpus': [{'name': 'Intel Graphics', 'vendor': 'Intel', 'memory_type': 'shared_or_unknown', 'total': None}],
                   'ram': {'total': 64 * GIB, 'available': 60 * GIB}}
        items, profile = advise_models([{'name': 'model', 'size': 3 * GIB}], runtime)
        self.assertIn('Intel Graphics', profile['label'])
        self.assertTrue(profile['identified'])
        self.assertFalse(profile['measured'])
        self.assertEqual(profile['memory_type'], 'shared_or_unknown')
        self.assertNotIn('vram_gib', profile)
        self.assertEqual(items[0]['recommendation']['level'], 'unknown')
        self.assertFalse(items[0]['recommendation']['measured_gpu'])
        self.assertIn('no confirma compatibilidad', items[0]['recommendation']['detail'])

    def test_measured_amd_capacity_is_estimated_not_backend_compatibility(self):
        runtime = {'gpus': [{'name': 'AMD Radeon', 'vendor': 'AMD', 'memory_type': 'reported_vram',
                            'total': 16384, 'used': 2048, 'free': 14336}]}
        items, profile = advise_models([{'name': 'model', 'size': 3 * GIB}], runtime)
        self.assertEqual(profile['vendor'], 'AMD')
        self.assertEqual(profile['vram_gib'], 16)
        self.assertEqual(items[0]['recommendation']['level'], 'recommended')
        self.assertTrue(items[0]['recommendation']['estimated'])
        self.assertIn('no demuestra compatibilidad', items[0]['recommendation']['detail'])

    def test_profile_uses_measured_capacity_for_each_card_not_name_guess(self):
        cases = [('NVIDIA GeForce GTX 1660 Ti', 6144, 6, 4096),
                 ('NVIDIA GeForce RTX 4060 Ti', 8192, 8, 4096),
                 ('NVIDIA GeForce RTX 4060 Ti', 16384, 16, 8192),
                 ('NVIDIA GeForce RTX 5080', 16384, 16, 8192),
                 ('GPU genérica', 12288, 12, 8192)]
        for name, mib, gib, context in cases:
            with self.subTest(name=name, mib=mib):
                profile = equipment_profile({'gpus': [{'name': name, 'total': mib, 'index': 0}]})
                self.assertEqual(profile['vram_gib'], gib)
                self.assertEqual(profile['num_ctx'], context)
                self.assertEqual(profile['gpu_name'], name)
                self.assertTrue(profile['measured'])
                self.assertIn('no garantiza', profile['description'].lower())

    def test_zero_free_memory_is_tight_capacity_not_unknown_measurement(self):
        result = recommendation({'size': 3 * GIB}, 8, free_gib=0)
        self.assertEqual(result['level'], 'ram')
        self.assertEqual(result['available_gib'], 0)
        self.assertTrue(result['estimated'])

    def test_context_and_actual_free_memory_change_the_estimate(self):
        model = {'size': 3 * GIB}
        self.assertEqual(recommendation(model, 6, context=4096)['level'], 'recommended')
        self.assertEqual(recommendation(model, 6, context=131072)['level'], 'ram')
        runtime = {'gpus': [{'name': 'GPU real', 'total': 16384, 'used': 1024, 'free': 2048}]}
        items, _ = advise_models([model], runtime)
        self.assertEqual(items[0]['recommendation']['free_gib'], 2)
        self.assertEqual(items[0]['recommendation']['level'], 'ram')

    def test_two_gpus_never_add_vram_or_reuse_an_aggregate_model_allocation(self):
        runtime = {'gpus': [{'name': 'GPU A', 'total': 8192, 'used': 1024},
                            {'name': 'GPU B', 'total': 8192, 'used': 1024}],
                   'running': [{'name': 'model', 'size_vram': 12 * GIB}]}
        items, profile = advise_models([{'name': 'model', 'size': 10 * GIB}], runtime)
        result = items[0]['recommendation']
        self.assertEqual(profile['vram_gib'], 8)
        self.assertEqual(result['available_gib'], 7)
        self.assertEqual(result['level'], 'ram')
        self.assertNotIn('reusable_model_gib', result)
        self.assertIn('no se suma VRAM', result['detail'])

    def test_loaded_model_memory_reuse_is_labeled_separately_from_free(self):
        runtime = {'gpus': [{'name': 'GPU real', 'total': 16384, 'free': 1024, 'used': 15360,
                             'attribution': {'own_vram_mib': 6144}}],
                   'running': [{'name': 'loaded', 'digest': 'fixture-digest', 'size_vram': 6 * GIB}]}
        items, _ = advise_models([{'name': 'loaded', 'digest': 'fixture-digest', 'size': 6 * GIB}, {'name': 'other', 'size': 6 * GIB}], runtime)
        self.assertEqual(items[0]['recommendation']['free_gib'], 1)
        self.assertEqual(items[0]['recommendation']['reusable_model_gib'], 6)
        self.assertEqual(items[0]['recommendation']['available_gib'], 7)
        self.assertEqual(items[1]['recommendation']['available_gib'], 1)

    def test_missing_or_nonfinite_measurements_do_not_suggest_compatibility(self):
        for gpu in [{'name': 'GPU', 'total': float('nan')}, {'name': 'GPU', 'total': 16384, 'used': None, 'free': None}]:
            with self.subTest(gpu=gpu):
                items, profile = advise_models([{'name': 'model', 'size': 3 * GIB}], {'gpus': [gpu]})
                self.assertEqual(items[0]['recommendation']['level'], 'unknown')
                json.dumps([items, profile], allow_nan=False)
        self.assertEqual(recommendation({'size': float('nan')}, 16)['level'], 'unknown')

    def test_comparisons_follow_detected_devices_and_measured_free_vram(self):
        cards = [{'name': 'GPU observada', 'uuid': 'card1', 'total': 10240, 'free': 9216},
                 {'name': 'GPU observada', 'uuid': 'card2', 'total': 8192, 'free': 1024}]
        items, _ = advise_models([{'name': 'model', 'size': 3 * GIB}], {'gpus': cards})
        comparisons = items[0]['gpu_recommendations']
        self.assertEqual({(item['device_id'], item['available_gib']) for item in comparisons}, {('card1', 9), ('card2', 1)})
        self.assertTrue(all(item['estimated'] and not item['comparison'] for item in comparisons))
        self.assertEqual({item['level'] for item in comparisons}, {'recommended', 'ram'})



if __name__ == '__main__':
    unittest.main()
