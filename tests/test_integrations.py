"""No vendor credentials or external requests; exercise real HTTP auth boundaries."""
import copy
import http.client
import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from backend.integrations import Integrations, MarketMCP, MarketAPI, _post, _api_get
from backend.server import create_server
from backend.service import BankError


CONFIG = {'name': '测试终端', 'url': 'https://market.example/mcp', 'token': 'test-private-token',
          'tools': {'news': {'name': 'search_news', 'queryKey': 'keyword', 'arguments': {'limit': 3}}}}
API_CONFIG = {'name': '财经 API', 'type': 'api', 'provider': 'custom', 'apiKey': 'API_UNIT_KEY_1234',
              'authMode': 'header', 'keyName': 'X-Api-Key', 'api': {
                  'news': {'url': 'https://news.example/search', 'queryKey': 'keyword', 'arguments': {'limit': 5}},
                  'quotes': {'url': 'https://news.example/quote', 'queryKey': 'symbol', 'arguments': {}}}}


class FakeMCP:
    def __init__(self, modern=False):
        self.calls = []
        self.readonly = True
        self.modern = modern

    def __call__(self, url, headers, payload, expected):
        self.calls.append((headers.copy(), copy.deepcopy(payload)))
        method = payload['method']
        if method == 'initialize':
            result = {'protocolVersion': '2025-11-25', 'capabilities': {'tools': {}}}
        elif method == 'notifications/initialized':
            return {}, None
        elif method == 'tools/list':
            result = {'tools': [
                {'name': 'search_news', 'annotations': {'readOnlyHint': self.readonly},
                 'inputSchema': {'type': 'object', 'properties': {'keyword': {'type': 'string'}}, 'required': ['keyword']}},
                {'name': 'place_order', 'annotations': {'readOnlyHint': False, 'destructiveHint': True}}]}
        else:
            result = {'content': [{'type': 'text', 'text': '最新新闻 https://news.example/item'}],
                      'structuredContent': {'asOf': '2026-11-25', 'items': [{'title': '市场观察'}]}}
        return {'jsonrpc': '2.0', 'id': expected, 'result': result}, None if self.modern else 'session-123'


class IntegrationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.transport = FakeMCP()
        self.integration = Integrations(self.root, self.transport)

    def tearDown(self):
        self.temp.cleanup()

    def operator(self, value):
        (self.root / '.local').mkdir(exist_ok=True)
        (self.root / '.local/integrations.json').write_text(json.dumps(value), encoding='utf-8')

    def test_configs_are_account_scoped_and_tokens_never_leave_server(self):
        result = self.integration.save_market('a', copy.deepcopy(CONFIG))
        self.assertNotIn('test-private-token', json.dumps(result))
        self.assertEqual(self.integration.status('b')['markets'], [])
        ident = result['markets'][0]['id']
        with self.assertRaises(BankError):
            self.integration.market_request('b', ident, 'news', '黄金')
        self.integration.remove_market('b', ident)
        self.assertEqual(len(self.integration.status('a')['markets']), 1)

    def test_rest_api_auth_modes_query_mapping_and_response_redaction(self):
        calls = []
        def transport(url, headers):
            calls.append((url, headers))
            return {'articles': [{'title': '市场新闻', 'url': 'https://news.example/article', 'publishedAt': '2026-11-25T08:00:00Z'}],
                    'echo': API_CONFIG['apiKey'], 'echoURL': url}
        self.integration.api_transport = transport
        for mode, key_name in [('bearer', 'X-Api-Key'), ('header', 'X-Finance-Key'), ('query', 'api_key')]:
            with self.subTest(mode=mode):
                config = {**copy.deepcopy(API_CONFIG), 'authMode': mode, 'keyName': key_name}
                status = self.integration.save_market('a', config)
                public = status['markets'][-1]
                self.assertEqual(public['type'], 'api')
                self.assertTrue(public['apiKeyConfigured'])
                self.assertNotIn(config['apiKey'], json.dumps(status))
                result = self.integration.market_request('a', public['id'], 'news', '黄金 市场')
                url, headers = calls[-1]
                self.assertEqual(parse_qs(urlsplit(url).query)['keyword'], ['黄金 市场'])
                self.assertEqual(parse_qs(urlsplit(url).query)['limit'], ['5'])
                if mode == 'bearer':
                    self.assertEqual(headers['Authorization'], 'Bearer ' + config['apiKey'])
                elif mode == 'header':
                    self.assertEqual(headers[key_name], config['apiKey'])
                else:
                    self.assertEqual(parse_qs(urlsplit(url).query)[key_name], [config['apiKey']])
                self.assertNotIn(config['apiKey'], json.dumps(result))
                self.assertIn('publishedAt', result['data']['structuredContent']['articles'][0])
                self.assertEqual(len(result['data']['content']), 1)
        self.assertEqual(self.transport.calls, [])

    def test_api_presets_and_operator_config_need_no_manual_tool_names(self):
        self.integration.api_transport = lambda url, headers: {'status': 'ok', 'articles': []}
        body = {'name': 'NewsAPI', 'type': 'api', 'provider': 'newsapi', 'apiKey': 'TEST_NEWSAPI_KEY'}
        state = self.integration.save_market('a', body)
        public = state['markets'][0]
        self.assertEqual(public['api']['news']['url'], 'https://newsapi.org/v2/everything')
        self.assertEqual(public['api']['news']['queryKey'], 'q')
        self.assertEqual(public['keyName'], 'X-Api-Key')
        self.assertNotIn('tools', public)
        self.integration.market_request('a', public['id'], 'news', 'finance')
        self.operator({'markets': [{'id': 'operator-news', **body}]})
        self.assertEqual(self.integration.status('b')['markets'][0]['api']['news']['queryKey'], 'q')

    def test_one_key_automatically_configures_news_quotes_and_instrument_search(self):
        calls = []
        def transport(url, headers):
            params = parse_qs(urlsplit(url).query); calls.append(params)
            if params['function'] == ['NEWS_SENTIMENT']:
                return {'feed': [{'title': '市场动态', 'time_published': '20261125T080000', 'summary': '新闻摘要', 'url': 'https://news.example/item'}]}
            return {'result': 'test-data'}
        self.integration.api_transport = transport
        state = self.integration.save_market('a', {'type': 'api', 'provider': 'alphavantage', 'apiKey': 'ALPHA_TEST_KEY'})
        source = state['markets'][0]
        self.assertEqual(source['name'], 'Alpha Vantage')
        self.assertEqual(set(source['api']), {'news', 'quotes', 'products'})
        for purpose, expected in [('news', 'NEWS_SENTIMENT'), ('quotes', 'GLOBAL_QUOTE'), ('products', 'SYMBOL_SEARCH')]:
            reply = self.integration.market_request('a', source['id'], purpose, 'aapl')
            self.assertEqual(calls[-1]['function'], [expected])
            self.assertEqual(calls[-1]['apikey'], ['ALPHA_TEST_KEY'])
            self.assertNotIn('ALPHA_TEST_KEY', json.dumps(reply))
        self.assertEqual(calls[0]['tickers'], ['AAPL'])
        self.assertEqual(calls[1]['symbol'], ['AAPL'])
        self.assertEqual(calls[2]['keywords'], ['aapl'])

    def test_provider_permission_notices_are_not_presented_as_market_data(self):
        config = {'type': 'api', 'provider': 'alphavantage', 'apiKey': 'TEST_KEY'}
        source = self.integration.save_market('a', config)['markets'][0]
        for field in ['Note', 'Information', 'Error Message']:
            self.integration.api_transport = lambda u, h, field=field: {field: 'vendor notice TEST_KEY'}
            with self.subTest(field=field), self.assertRaises(BankError) as error:
                self.integration.market_request('a', source['id'], 'news', 'AAPL')
            self.assertEqual(error.exception.code, 'API_PROVIDER_NOTICE')
            self.assertNotIn('TEST_KEY', str(error.exception))

    def test_api_key_retention_and_destination_change_requires_a_new_key(self):
        body = copy.deepcopy(API_CONFIG)
        ident = self.integration.save_market('a', body)['markets'][0]['id']
        edit = {**copy.deepcopy(API_CONFIG), 'id': ident, 'apiKey': '', 'name': '改名'}
        self.integration.save_market('a', edit)
        self.assertEqual(self.integration.markets['a'][ident]['apiKey'], API_CONFIG['apiKey'])
        edit['api']['news']['url'] = 'https://different.example/news'
        with self.assertRaises(BankError) as error:
            self.integration.save_market('a', edit)
        self.assertEqual(error.exception.code, 'API_KEY_REQUIRED')
        self.assertEqual(self.integration.status('b')['markets'], [])
        with self.assertRaises(BankError):
            self.integration.market_request('b', ident, 'news', 'finance')

    def test_api_configuration_rejects_headers_inline_secrets_and_unsafe_endpoints(self):
        for changes in [{'apiKey': ''}, {'apiKey': 'bad\r\nvalue'}, {'keyName': 'Host'}, {'authMode': 'post'}, {'provider': 'unknown'}]:
            with self.subTest(changes=changes), self.assertRaises(BankError):
                self.integration.save_market('a', {**copy.deepcopy(API_CONFIG), **changes})
        for binding in [
            {'url': 'http://localhost/news'},
            {'url': 'https://news.example/news?api_key=secret'},
            {'url': 'https://news.example/news', 'arguments': {'apiKey': 'secret'}},
            {'url': 'https://news.example/news', 'arguments': {'nested': {'x': 1}}}]:
            with self.subTest(binding=binding), self.assertRaises(BankError):
                self.integration.save_market('a', {**copy.deepcopy(API_CONFIG), 'api': {'news': binding}})
        with self.assertRaises(BankError):
            self.integration.save_market('a', {**copy.deepcopy(API_CONFIG), 'api': {'trade': {'url': 'https://news.example/buy'}}})

    def test_api_errors_are_sanitized_and_redirects_not_followed(self):
        secret = API_CONFIG['apiKey']
        client = MarketAPI(API_CONFIG, lambda u, h: {'error': 'bad ' + secret})
        with self.assertRaises(BankError) as error:
            client.query(API_CONFIG['api']['news'], 'finance')
        self.assertNotIn(secret, str(error.exception))
        for address in ['127.0.0.1', '169.254.169.254', '10.1.2.3']:
            with patch('backend.integrations.socket.getaddrinfo', return_value=[(2, 1, 6, '', (address, 443))]), self.assertRaises(BankError):
                _api_get('https://news.example/search', {})
        with patch('backend.integrations._public_connection') as connect:
            connection = connect.return_value[0]
            connect.return_value = (connection, '/news')
            connection.getresponse.return_value.status = 302
            with self.assertRaises(BankError):
                _api_get('https://news.example/search', {})
            self.assertEqual(connection.request.call_count, 1)
            self.assertEqual(connection.request.call_args.args[0], 'GET')

    def test_query_uses_handshake_session_and_only_explicitly_bound_tool(self):
        ident = self.integration.save_market('a', copy.deepcopy(CONFIG))['markets'][0]['id']
        reply = self.integration.market_request('a', ident, 'news', '黄金')
        self.assertEqual(reply['source'], '测试终端')
        self.assertIn('fetchedAt', reply)
        self.assertEqual([p['method'] for _, p in self.transport.calls],
                         ['initialize', 'notifications/initialized', 'tools/list', 'tools/call'])
        headers, payload = self.transport.calls[-1]
        self.assertEqual(headers['Mcp-Session-Id'], 'session-123')
        self.assertEqual(payload['params']['arguments'], {'keyword': '黄金', 'limit': 3})
        self.assertNotIn('balance', json.dumps(payload))
        self.assertNotIn('test-private-token', json.dumps(reply))

    def test_non_readonly_and_unknown_purposes_never_call_tools(self):
        ident = self.integration.save_market('a', copy.deepcopy(CONFIG))['markets'][0]['id']
        self.transport.readonly = False
        with self.assertRaises(BankError):
            self.integration.market_request('a', ident, 'news', '黄金')
        self.assertNotIn('tools/call', [p['method'] for _, p in self.transport.calls])
        for purpose in ['quotes', 'buy', 'transfer']:
            with self.assertRaises(BankError):
                self.integration.market_request('a', ident, purpose, 'test')

    def test_modern_protocol_has_no_legacy_initialization(self):
        config = {**copy.deepcopy(CONFIG), 'protocolVersion': '2026-07-28'}
        transport = FakeMCP(modern=True)
        MarketMCP(config, transport).query(config['tools']['news'], 'market')
        self.assertEqual([p['method'] for _, p in transport.calls], ['tools/list', 'tools/call'])
        headers, payload = transport.calls[-1]
        self.assertEqual(headers['Mcp-Method'], 'tools/call')
        self.assertEqual(headers['Mcp-Name'], 'search_news')
        self.assertIn('_meta', payload['params'])

    def test_private_networks_and_credential_urls_are_rejected(self):
        for url in ['http://localhost/mcp', 'https://user:pass@public.example/mcp', 'https://public.example:8443/mcp']:
            with self.assertRaises(BankError):
                self.integration.save_market('a', {**copy.deepcopy(CONFIG), 'url': url})
        for address in ['127.0.0.1', '10.0.0.1', '169.254.169.254', '::1']:
            with patch('backend.integrations.socket.getaddrinfo', return_value=[(2, 1, 6, '', (address, 443))]):
                with self.assertRaises(BankError):
                    _post('https://public.example/mcp', {}, {}, 1)

    def test_bad_configuration_and_required_tool_arguments(self):
        for body in [{**CONFIG, 'name': []}, {**CONFIG, 'token': 'bad\nsecret'}, {**CONFIG, 'token': 'bad\x00token'}, {**CONFIG, 'id': 123}, {**CONFIG, 'protocolVersion': []}, {**CONFIG, 'tools': {'buy': {}}}]:
            with self.assertRaises(BankError):
                self.integration.save_market('a', copy.deepcopy(body))
        c = copy.deepcopy(CONFIG); c['tools']['news']['queryKey'] = ''
        ident = self.integration.save_market('a', c)['markets'][0]['id']
        with self.assertRaises(BankError):
            self.integration.market_request('a', ident, 'news', 'market')

    def test_oauth_missing_config_is_honest(self):
        self.assertTrue(all(not p['configured'] for p in self.integration.status('a')['authorization']))
        with self.assertRaises(BankError) as error:
            self.integration.authorize('a', 'wechat')
        self.assertEqual(error.exception.code, 'AUTH_PROVIDER_NOT_CONFIGURED')

    def test_oauth_state_is_bound_to_user_and_single_use(self):
        self.operator({'authorization': {'wechat': {'appId': 'wx-test', 'redirectUri': 'https://tropos.example/oauth-callback.html'}}})
        start = self.integration.authorize('a', 'wechat')
        parsed = urlsplit(start['url']); query = parse_qs(parsed.query)
        self.assertEqual(parsed.hostname, 'open.weixin.qq.com')
        state = query['state'][0]
        with self.assertRaises(BankError):
            self.integration.complete('b', {'state': state, 'code': 'fake-code'})
        reply = self.integration.complete('a', {'state': state, 'code': 'fake-code'})
        self.assertEqual(reply['status'], 'callback_received')
        self.assertNotIn('fake-code', json.dumps(self.integration.status('a')))
        with self.assertRaises(BankError):
            self.integration.complete('a', {'state': state, 'code': 'fake-code'})

    def test_oauth_expiration_alipay_and_bank_app_url(self):
        self.operator({'authorization': {
            'alipay': {'appId': 'alipay-test', 'redirectUri': 'https://tropos.example/oauth-callback.html'},
            'bank': {'name': '测试银行', 'authorizeUrl': 'https://bank.example/authorize', 'redirectUri': 'https://tropos.example/oauth-callback.html', 'appUrl': 'testbank://authorize?url={authorizationUrl}'}}})
        start = self.integration.authorize('a', 'alipay')
        self.assertEqual(urlsplit(start['url']).hostname, 'openauth.alipay.com')
        state = parse_qs(urlsplit(start['url']).query)['state'][0]
        self.integration.states[state]['expires'] = 0
        with self.assertRaises(BankError):
            self.integration.complete('a', {'state': state, 'code': 'fake'})
        start = self.integration.authorize('a', 'bank')
        self.assertIn('https%3A%2F%2Fbank.example', start['appUrl'])


class IntegrationHTTPTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.server = create_server(port=0, db_path=Path(self.temp.name)/'bank.sqlite')
        self.server.integrations = Integrations(self.temp.name, FakeMCP())
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown(); self.server.server_close(); self.thread.join(); self.temp.cleanup()

    def call(self, method, path, body=None, token=None, headers=None):
        conn = http.client.HTTPConnection('127.0.0.1', self.server.server_port, timeout=10)
        hs = {'Content-Type': 'application/json', **(headers or {})}
        if token: hs['Authorization'] = 'Bearer ' + token
        conn.request(method, path, json.dumps(body) if body is not None else None, hs)
        response = conn.getresponse(); raw = response.read(); status = response.status; conn.close()
        return status, json.loads(raw) if response.getheader('Content-Type','').startswith('application/json') else raw

    def test_real_http_auth_queries_and_ledger_unchanged(self):
        self.assertEqual(self.call('GET', '/api/integrations')[0], 401)
        token = self.call('POST', '/api/sessions', {'persona': 'C'})[1]['token']
        before = self.call('GET', '/api/state', token=token)[1]
        status, data = self.call('POST', '/api/integrations/markets', CONFIG, token)
        self.assertEqual(status, 200)
        ident = data['markets'][0]['id']
        status, reply = self.call('POST', f'/api/integrations/markets/{ident}/query', {'purpose': 'news', 'query': '黄金'}, token)
        self.assertEqual(status, 200)
        self.assertEqual(reply['purpose'], 'news')
        after = self.call('GET', '/api/state', token=token)[1]
        self.assertEqual(before, after)
        self.assertEqual(self.call('POST', '/api/integrations/authorization/wechat', {}, token)[0], 400)
        self.assertEqual(self.call('POST', '/api/integrations/authorization/wechat', {'confirmation': True}, token)[0], 409)
        self.assertEqual(self.call('DELETE', f'/api/integrations/markets/{ident}', {}, token)[0], 200)

    def test_api_key_source_works_through_same_authenticated_query_route(self):
        self.server.integrations.api_transport = lambda u, h: {'articles': [{'title': '测试新闻', 'url': 'https://news.example/item'}]}
        token = self.call('POST','/api/sessions',{'persona':'C'})[1]['token']
        before = self.call('GET','/api/state',token=token)[1]
        status, data = self.call('POST','/api/integrations/markets',API_CONFIG,token)
        self.assertEqual(status,200)
        self.assertNotIn(API_CONFIG['apiKey'],json.dumps(data))
        ident = data['markets'][0]['id']
        status, reply = self.call('POST',f'/api/integrations/markets/{ident}/query',{'purpose':'news','query':'财经'},token)
        self.assertEqual(status,200)
        self.assertEqual(reply['data']['content'][0]['text'],'测试新闻\nhttps://news.example/item')
        self.assertEqual(self.call('GET','/api/state',token=token)[1],before)
        self.assertEqual(self.call('POST',f'/api/integrations/markets/{ident}/query',{'purpose':'trade','query':'buy'},token)[0],400)

    def test_cross_site_callback_landing_is_narrowly_allowed(self):
        path = '/oauth-callback.html?state=' + 'a'*32 + '&code=test%2Bcode'
        self.assertEqual(self.call('GET', path, headers={'Sec-Fetch-Site':'cross-site'})[0], 200)
        for path in ['/api/integrations', '/demo.html', '/assets/integrations-ui.js']:
            self.assertEqual(self.call('GET', path, headers={'Sec-Fetch-Site':'cross-site'})[0], 403)
        self.assertEqual(self.call('GET', '/oauth-callback.html?state='+'a'*32+'&code=x&code=y')[0], 400)
        self.assertEqual(self.call('GET', '/assets/integrations-ui.js')[0], 200)


if __name__ == '__main__':
    unittest.main()
