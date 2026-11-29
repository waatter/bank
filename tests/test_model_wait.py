"""Unlimited model waits reach the transport as None, while explicit limits work."""
import http.server
import json
import os
import threading
import time
import unittest
from unittest.mock import MagicMock, patch

from backend.model import IntentPlanner, ModelConfig, ModelFailure
from backend.model_center import ModelCenter, _timeout
from backend.service import BankError
from tests import test_market_assistant as fixtures


class ModelWaitTests(unittest.TestCase):
    def test_zero_default_and_environment_policy(self):
        self.assertIsNone(ModelConfig().request_timeout())
        for value,expected in [('0',0),('240',240),('3600',3600),('-1',0),('nan',0),('inf',0),('oops',0)]:
            with patch.dict(os.environ,{'TROPOS_LLM_TIMEOUT':value}):config=ModelConfig.from_env()
            self.assertEqual(config.timeout,expected);self.assertEqual(_timeout(value),expected)

    def test_public_configuration_accepts_unlimited_or_long_custom_wait(self):
        for value in (0,120,600,3600):
            config=ModelCenter._validate_config('TEST_ONLY_KEY','https://models.example/v1','model',value)
            self.assertEqual(config[3],value)
        for value in (False,None,-1,0.5,3601,float('inf'),float('nan')):
            with self.assertRaises(BankError):ModelCenter._validate_config('TEST_ONLY_KEY','https://models.example/v1','model',value)

    def test_all_generation_protocols_receive_none_or_exact_user_limit(self):
        for limit in (0,240):
            for provider,url,model,method,args in [
                ('deepseek','https://api.deepseek.com','deepseek-flash','_chat_conversation_answer',('问题',[])),
                ('kimi','https://api.moonshot.cn/v1','kimi-k3','_chat_conversation_answer',('问题',[])),
                ('openai','https://api.openai.com/v1','gpt-5','_openai_conversation_answer',('问题',[])),
                ('qwen','https://dashscope.aliyuncs.com/compatible-mode/v1','qwen-plus','_native_qwen_conversation_answer',('问题',[])),
                ('structured','https://api.deepseek.com','deepseek-flash','_llm_json',('只输出JSON','问题')),
            ]:
                with self.subTest(provider=provider,limit=limit):
                    planner=IntentPlanner(ModelConfig('TEST_ONLY_KEY',url,model,limit))
                    opener=MagicMock();opener.open.side_effect=TimeoutError()
                    with patch('backend.model._provider_opener',return_value=opener):
                        with self.assertRaises(ModelFailure):getattr(planner,method)(*args)
                    self.assertEqual(opener.open.call_args.kwargs['timeout'],None if limit==0 else limit)
                    self.assertEqual(opener.open.call_count,1)

    def test_real_delayed_model_finishes_without_deadline_and_explicit_short_wait_fails(self):
        class SlowModel(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                self.rfile.read(int(self.headers['Content-Length']))
                time.sleep(1.15)
                raw=json.dumps({'choices':[{'finish_reason':'stop','message':{'content':'## 结论\n延迟生成的完整回答。'}}]}).encode()
                try:
                    self.send_response(200);self.send_header('Content-Length',str(len(raw)));self.end_headers();self.wfile.write(raw)
                except OSError:pass
            def log_message(self,*args):pass
        server=http.server.ThreadingHTTPServer(('127.0.0.1',0),SlowModel)
        thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
        url=f'http://127.0.0.1:{server.server_port}'
        try:
            long=IntentPlanner(ModelConfig('TEST_ONLY_KEY',url,'mock',0)).answer_conversation('请回答',[])
            self.assertEqual(long['mode'],'llm_chat');self.assertIn('完整回答',long['reply'])
            short=IntentPlanner(ModelConfig('TEST_ONLY_KEY',url,'mock',1))._chat_conversation_answer
            with self.assertRaisesRegex(ModelFailure,'provider_timed_out'):short('请回答',[])
        finally:server.shutdown();server.server_close();thread.join()


class ModelWaitHTTPTests(unittest.TestCase):
    setUp=fixtures.MarketDialogueHTTPTests.setUp
    tearDown=fixtures.MarketDialogueHTTPTests.tearDown
    call=fixtures.MarketDialogueHTTPTests.call

    def test_model_center_saves_and_reports_zero_and_long_wait_without_key_echo(self):
        session=self.call('POST','/api/sessions',{'persona':'C'})[1];token=session['token']
        for limit in (0,240):
            status,data=self.call('PUT','/api/model-center/personal/providers/kimi',
                {'apiKey':'PRIVATE_WAIT_TEST_KEY','baseUrl':'https://api.moonshot.cn/v1','model':'kimi-k3','timeout':limit,'confirmation':True},token)
            self.assertEqual(status,200)
            provider=next(p for p in data['providers'] if p['id']=='mine-kimi')
            self.assertEqual(provider['timeout'],limit);self.assertNotIn('PRIVATE_WAIT_TEST_KEY',json.dumps(data))
