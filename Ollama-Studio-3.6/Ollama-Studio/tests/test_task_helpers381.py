import json
import threading
import unittest

import test_http
from task_helpers import browser_output, forecast, weather_request


class TaskHelpers381Tests(unittest.TestCase):
    setUp = test_http.HttpTests.setUp
    close_server = test_http.HttpTests.close_server
    request = test_http.HttpTests.request
    run_payload = test_http.HttpTests.run_payload
    await_job = test_http.HttpTests.await_job

    def test_implicit_html_is_required_and_created_for_tables(self):
        prompt = ('¿Puedes crearme una carpeta que se llame eliseo con un programa que me imprima '
                  'las 10 tabals de multiplicar en javascript para abrirlo con el navegador?')
        self.assertEqual(browser_output(prompt), 'eliseo/index.html')
        code, result = self.request('POST','/api/run',self.run_payload(prompt=prompt))
        self.assertEqual(code,202,result)
        job = self.await_job(result['job_id'])['result']
        self.assertEqual(job['status'],'verified')
        html = (self.project/'eliseo/index.html').read_text()
        self.assertIn('tabla <= 10',html)
        self.assertIn('factor <= 10',html)
        self.assertEqual(job['evidence']['completion']['expected_files'], ['eliseo/index.html'])

    def test_an_empty_folder_cannot_verify_an_implicit_web_deliverable(self):
        self.client.responses = [
            test_http.text_response(test_http.envelope([('make_directory', {'path':'ensayo'})])),
            *[test_http.text_response(test_http.envelope(message='Listo.')) for _ in range(4)]
        ]
        prompt = 'Crea una carpeta llamada ensayo con un programa JavaScript para abrirlo en el navegador.'
        code, started = self.request('POST','/api/run',self.run_payload(
            prompt=prompt, options={'protocol':'json','max_steps':4}))
        self.assertEqual(code,202,started)
        result = self.await_job(started['job_id'])['result']
        self.assertTrue((self.project/'ensayo').is_dir())
        self.assertEqual(result['status'],'incomplete',result)
        self.assertIn('ensayo/index.html',result['evidence']['completion']['missing_files'])

    def test_search_uses_configured_searxng_on_eligible_failure(self):
        from unittest.mock import patch
        from web_tools import WebError, WebTools
        tools = WebTools({'enabled':True, 'provider':'ddgs', 'searxng_url':'https://example.com/'})
        with patch('web_tools.run_worker',side_effect=[WebError('Sin resultados'),
                   {'results':[{'url':'https://docs.python.org/3/', 'title':'Python'}]}]) as call:
            result=tools.search('Python docs')
            self.assertEqual([c.args[0]['provider'] for c in call.call_args_list],['ddgs','searxng'])
        self.assertTrue(result['fallback'])
        self.assertEqual(result['sources'][0]['url'],'https://docs.python.org/3/')

    def test_weather_uses_state_and_municipality_without_a_search(self):
        urls = []
        def fetch(url):
            urls.append(url)
            if len(urls) == 1:
                data={'results':[
                    {'name':'Arandas','admin1':'Estado de Guanajuato','country_code':'MX','latitude':1,'longitude':2},
                    {'name':'Arandas','admin1':'Estado de Jalisco','admin2':'Encarnación de Díaz','country_code':'MX','latitude':3,'longitude':4},
                    {'name':'Arandas','admin1':'Estado de Jalisco','admin2':'Arandas','country_code':'MX',
                     'country':'México','latitude':20.70551,'longitude':-102.34514}]}
            else:
                data={'daily':{'time':['2026-12-01'],'temperature_2m_min':[9.2],'temperature_2m_max':[26.8],
                               'precipitation_probability_max':[10]}}
            return {'body':json.dumps(data).encode()}
        spec=weather_request('¿Qué clima tendremos hoy en Arandas Jalisco México?')
        result=forecast(spec,True,lambda event:None,threading.Event(),fetch=fetch)
        self.assertEqual(result['status'],'responded')
        self.assertIn('26.8 °C',result['text'])
        self.assertIn('latitude=20.70551',urls[1])
        self.assertEqual(len(result['evidence']['web_actions']),2)
        urls.clear()
        self.assertEqual(forecast(spec,False,lambda event:None,threading.Event(),fetch=fetch)['status'],'incomplete')
        self.assertFalse(urls)
