"""Picos observados durante una ejecución, con el mismo monitor del panel."""
from __future__ import annotations

import threading


class ResourceWindow:
    def __init__(self, app, *, interval=None):
        self.app = app
        self.interval = interval or app.preferences().get('monitor_interval', 3) or 5
        self.stop = threading.Event()
        self.lock = threading.Lock()
        self.thread = None
        self.samples = 0
        self.last_timestamp = None
        self.pss = self.rss = None
        self.ram_available = None
        self.gpus = {}
        self.disks = {}
        engine = app.compute.engine()
        self.engine = engine.get('profile')
        self.engine_version = engine.get('version')

    def __enter__(self):
        if self.app.compute.paths is not None:
            self.thread = threading.Thread(target=self._poll, daemon=True, name='studio-telemetry')
            self.thread.start()
        return self

    def _poll(self):
        while not self.stop.is_set():
            try:
                self.record(self.app.hardware.sample(self.interval))
            except (OSError, ValueError, RuntimeError):
                pass
            self.stop.wait(self.interval)

    @staticmethod
    def maximum(old, new):
        return new if old is None else old if new is None else max(old, new)

    def record(self, sample):
        with self.lock:
            timestamp = sample.get('sampled_at')
            if timestamp == self.last_timestamp:
                return
            self.last_timestamp = timestamp
            self.samples += 1
            own = [row for row in sample.get('processes', []) if row.get('role') in ('ollama', 'worker')]
            if own and all(row.get('pss') is not None for row in own):
                self.pss = self.maximum(self.pss, sum(row['pss'] for row in own))
            rss = [row['rss'] for row in own if row.get('rss') is not None]
            self.rss = self.maximum(self.rss, max(rss) if rss else None)
            free = sample.get('ram', {}).get('available')
            if free is not None:
                self.ram_available = free if self.ram_available is None else min(self.ram_available, free)
            for row in sample.get('storage', []):
                if row['roles'] and row.get('read_bytes_s') is not None:
                    key = row['id']
                    self.disks[key] = self.maximum(self.disks.get(key), row['read_bytes_s'])
            for card in sample.get('gpus', [])[:32]:
                key = card.get('id')
                if not key:
                    continue
                attributed = card.get('attribution') or {}
                reading = self.gpus.setdefault(key, {'id': key, 'name': card['name'], 'vram_peak_mib': None,
                                                      'temperature_peak_c': None, 'power_peak_w': None,
                                                      'pcie_generation_peak': None, 'pcie_width_peak': None,
                                                      'runner_observed': False, 'attribution_read': False})
                reading['vram_peak_mib'] = self.maximum(reading['vram_peak_mib'], attributed.get('own_vram_mib'))
                reading['temperature_peak_c'] = self.maximum(reading['temperature_peak_c'], card.get('temp'))
                reading['power_peak_w'] = self.maximum(reading['power_peak_w'], card.get('watts'))
                reading['pcie_generation_peak'] = self.maximum(reading['pcie_generation_peak'], card.get('pcie_generation'))
                reading['pcie_width_peak'] = self.maximum(reading['pcie_width_peak'], card.get('pcie_width'))
                reading['runner_observed'] |= bool(attributed.get('processes'))
                reading['attribution_read'] |= bool(attributed)

    def finish(self):
        if self.app.compute.paths is not None:
            try:
                self.record(self.app.hardware.active_processes())
            except (OSError, ValueError, RuntimeError):
                pass

    def __exit__(self, *_):
        self.stop.set()
        if self.thread is not None:
            self.thread.join(timeout=.12)

    def summary(self):
        with self.lock:
            return {'compute': self.engine, 'engine_version': self.engine_version, 'resource_samples': self.samples,
                    'ollama_pss_peak_bytes': self.pss,
                    'ollama_rss_max_process_bytes': self.rss, 'system_ram_available_min_bytes': self.ram_available,
                    'gpu_observed': [dict(row) for row in self.gpus.values()],
                    'volume_read_peaks_bytes_s': dict(self.disks)}
