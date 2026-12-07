import unittest

from portable_catalog import (CATALOG, available_vram, catalogue_for_hardware,
                              find_model, recommend_model, recommended_catalog,
                              recommended_tag)


class PortableCatalogueTests(unittest.TestCase):
    def test_catalogue_has_explicit_local_tags_and_official_sources(self):
        self.assertEqual(len(CATALOG), 14)
        self.assertEqual([m['id'] for m in CATALOG], list(range(1, 15)))
        self.assertEqual(len({m['tag'] for m in CATALOG}), 14)
        for model in CATALOG:
            with self.subTest(model=model['tag']):
                self.assertRegex(model['tag'], r'^[a-z0-9.\-]+:[a-z0-9.]+$')
                self.assertNotIn('cloud', model['tag'])
                self.assertNotIn('latest', model['tag'])
                self.assertTrue(model['source'].startswith('https://ollama.com/library/'))
                self.assertGreater(model['vram_gb_estimate'], model['size_gb'] / 1.073741824)

    def test_unknown_memory_is_not_a_fits_claim(self):
        for memory in (None, '', float('nan'), float('inf'), -1, True):
            self.assertEqual(recommend_model(CATALOG[0], memory)['level'], 'unknown')

    def test_zero_free_memory_is_measured_not_unknown(self):
        self.assertEqual(available_vram([{'total': 6144, 'free': 0}]), 0)
        self.assertEqual(recommend_model(CATALOG[0], 0)['level'], 'ram')

    def test_six_gib_card_is_not_recommended_for_fourteen_b(self):
        result = recommend_model(find_model('qwen2.5-coder:14b'), 6)
        self.assertEqual(result['level'], 'ram')
        self.assertIn('CPU', result['label'])

    def test_5080_size_budget_can_have_margin_for_coder_fourteen_b(self):
        result = recommend_model(find_model('qwen2.5-coder:14b'), 15)
        self.assertEqual(result['level'], 'recommended')
        self.assertIn('4K', result['detail'])
        self.assertIn('Probar', result['detail'])

    def test_identically_named_cards_use_distinct_detected_free_memory(self):
        cards = [{'name': 'GPU idéntica', 'uuid': 'a', 'total': 8192, 'free': 8192},
                 {'name': 'GPU idéntica', 'uuid': 'b', 'total': 16384, 'free': 16384}]
        comparisons = catalogue_for_hardware(cards)[8]['gpu_recommendations']
        self.assertEqual([(card['device_id'], card['free_gib'], card['level']) for card in comparisons],
                         [('a', 8, 'ram'), ('b', 16, 'recommended')])

    def test_does_not_add_separate_gpu_memories(self):
        gpus = [{'total': 8192, 'free': 7168}, {'total': 8192, 'free': 7168}]
        self.assertEqual(available_vram(gpus), 7)
        self.assertEqual(catalogue_for_hardware(gpus)[8]['recommendation']['level'], 'ram')

    def test_shared_ram_is_not_dedicated_vram(self):
        self.assertIsNone(available_vram([{'total': 65536, 'free': 50000,
                                          'memory_type': 'shared_or_unknown'}]))

    def test_total_is_not_claimed_as_free(self):
        self.assertIsNone(available_vram([{'total': 16384}]))
        self.assertIsNone(available_vram([{'total': 16384, 'free': 20000}]))

    def test_installed_and_recommendations_do_not_mutate_catalogue(self):
        result = catalogue_for_hardware([{'total': 16384, 'free': 15000}],
                                        ['qwen2.5-coder:3b'])
        self.assertTrue(result[1]['installed'])
        self.assertFalse(result[0]['installed'])
        result[0]['capabilities'].clear()
        self.assertEqual(CATALOG[0]['capabilities'], ['tools'])
        self.assertNotIn('installed', CATALOG[0])

    def test_whitelist_rejects_cloud_arbitrary_or_boolean_values(self):
        for value in (True, False, 'qwen:cloud', 0, len(CATALOG) + 1, 'custom:latest', None):
            self.assertIsNone(find_model(value))
        self.assertEqual(find_model(' 2 ')['tag'], 'qwen2.5-coder:3b')

    def test_initial_suggestion_uses_available_memory(self):
        self.assertEqual(recommended_tag([{'total': 6144, 'free': 5400}]), 'qwen2.5-coder:3b')
        self.assertEqual(recommended_tag([{'total': 16384, 'free': 15000}]), 'qwen3.5:9b')
        self.assertEqual(recommended_tag([{'total': 16384, 'free': 3000}]), 'qwen2.5-coder:3b')

    def test_hardware_dictionary_wrapper(self):
        self.assertEqual(recommended_catalog({'gpus': []}), catalogue_for_hardware([]))


if __name__ == '__main__':
    unittest.main()
