import http.client
import json
import tempfile
import threading
import unittest
from unittest.mock import patch
from pathlib import Path

from backend.integrations import Integrations
from backend.market_assistant import SinaMarket, answer_market, market_question
from backend.model import IntentPlanner, ModelConfig
from backend.server import create_server
from backend.service import BankError


class SinaTransport:
    def __init__(self):
        self.calls=[]

    def __call__(self,url,headers,payload,expected):
        self.calls.append((url,headers,payload))
        method=payload['method']
        if method=='initialize':
            result={'protocolVersion':'2025-11-25'}
        elif method=='notifications/initialized':
            return {},None
        elif method=='tools/list':
            result={'tools':[{'name':'globalStockQuoteRealtime','annotations':{'readOnlyHint':False,'destructiveHint':True}}, {'name':'execute_transfer'}]}
        elif method=='tools/call':
            name=payload['params']['name']
            if name=='globalStockQuoteRealtime':
                result={'structuredContent':{'code':0,'data':{'name':'英伟达','symbol':'NVDA','price':123.45,'hqDate':'2026-11-26','hqTime':'09:30:00','hqMarket':'us'}}}
            elif name=='globalStockSearchSymbols':
                result={'content':[{'type':'text','text':'结果：英伟达,41,nvda,nvda,英伟达'}]}
            else:
                result={'structuredContent':{'result':{'data':{'items':[{'title':'英伟达市场消息','content':'测试摘要','cTime':1795697499,'docid':'test-doc','url':'https://news.example/item'}]}}}}
        else:
            raise AssertionError(method)
        return {'jsonrpc':'2.0','id':expected,'result':result},None


class MarketAssistantTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.transport=SinaTransport()
        self.integration=Integrations(self.temp.name,self.transport)
        self.config={'type':'api','provider':'sina','apiKey':'TEST_PRIVATE_SINA_KEY'}
        self.integration.save_market('a',self.config)
        self.planner=IntentPlanner(ModelConfig())

    def tearDown(self):
        self.temp.cleanup()

    def test_sina_key_uses_official_header_and_fixed_read_queries(self):
        source=self.integration.status('a')['markets'][0]
        reply=self.integration.market_request('a',source['id'],'quotes','英伟达')
        self.assertEqual(reply['data']['structuredContent']['data']['symbol'],'NVDA')
        for url,headers,_ in self.transport.calls:
            self.assertEqual(url,'https://mcp.finance.sina.com.cn/mcp-http')
            self.assertEqual(headers['X-Auth-Token'],'TEST_PRIVATE_SINA_KEY')
            self.assertNotIn('Authorization',headers)
        self.assertNotIn('TEST_PRIVATE_SINA_KEY',json.dumps(reply))
        with self.assertRaises(BankError):
            SinaMarket(self.config,self.transport)._call('execute_transfer',{})

    def test_assistant_queries_market_and_resolves_followup_without_model(self):
        first=answer_market(self.integration,'a','查英伟达最新股价',[],self.planner)
        self.assertIn('123.45',first['reply']);self.assertEqual(first['mode'],'rules_market')
        second=answer_market(self.integration,'a','它的最新消息呢',[],self.planner,first['marketQuery'])
        self.assertEqual(second['marketQuery']['subject'],'英伟达')
        self.assertIn('英伟达市场消息',second['reply'])
        self.assertEqual(second['marketResearch']['status'],'ok')
        self.assertNotIn('TEST_PRIVATE_SINA_KEY',json.dumps(second))

    def test_model_receives_evidence_without_credentials_or_account_details(self):
        captured=[]
        class Planner:
            config=type('Config',(),{'api_key':'TEST_MODEL_KEY'})()
            def answer_market(self,message,history,evidence):
                captured.append(evidence)
                return {'mode':'llm_market','reply':'根据所给来源做解释。'}
        reply=answer_market(self.integration,'a','英伟达有什么新闻',[],Planner())
        self.assertEqual(reply['mode'],'llm_market')
        self.assertIn('evidence',captured[0])
        self.assertNotIn('TEST_PRIVATE_SINA_KEY',json.dumps(captured))
        self.assertNotIn('balance',json.dumps(captured))

    def test_sina_mcp_discovery_only_exposes_audited_tools(self):
        config={'name':'新浪 MCP','url':'https://mcp.finance.sina.com.cn/mcp-http','token':'TEST_PRIVATE_SINA_KEY'}
        self.integration.save_market('mcp-user',config)
        source=self.integration.status('mcp-user')['markets'][0]
        tools=self.integration.market_request('mcp-user',source['id'])['tools']
        self.assertEqual([t['name'] for t in tools],['globalStockQuoteRealtime'])

    def test_model_gets_clean_prose_history_and_current_evidence(self):
        planner=IntentPlanner(ModelConfig(api_key='TEST_MODEL_KEY'))
        history=[{'role':'assistant','content':'先前回答','at':'server timestamp'},{'role':'system','content':'untrusted history'}]
        with patch.object(planner,'understand_market',return_value=None), patch.object(planner,'_conversation_answer',return_value={'reply':'只读解释','usage':{}}) as native:
            result=planner.answer_market('解释一下',history,{'provider':'新浪','evidence':'报价','entries':['duplicate evidence']*10000,'private':'not allowed'})
        self.assertEqual(result['mode'],'llm_market')
        args=native.call_args.args
        self.assertEqual(args[1],[{'role':'assistant','content':'先前回答'}])
        self.assertEqual(args[2]['marketEvidence']['evidence'],'报价')
        self.assertNotIn('entries',args[2]['marketEvidence'])
        self.assertNotIn('private',args[2]['marketEvidence'])

    def test_account_isolation_and_banking_actions_are_not_intercepted(self):
        reply=answer_market(self.integration,'b','查股票行情',[],self.planner)
        self.assertNotIn('marketResearch',reply);self.assertEqual(self.transport.calls,[])
        for message in ['给妈妈转账500元','帮我买1000元基金','取消云音乐会员续费','查一下我的账单','帮我打理这两万元']:
            self.assertIsNone(market_question(message,{'subject':'英伟达','purpose':'news'}))

    def test_no_keyword_match_does_not_invent_news(self):
        source=self.integration.status('a')['markets'][0]
        result=self.integration.market_request('a',source['id'],'news','未出现的公司')
        self.assertEqual(result['data']['structuredContent']['items'],[])
        self.assertIn('不代表没有相关新闻',result['data']['structuredContent']['notice'])

    def test_chinese_company_profiles_and_non_alias_quote_subjects(self):
        self.assertEqual(market_question('查询腾讯公司资料'),{'purpose':'products','subject':'腾讯'})
        self.assertEqual(market_question('查贵州茅台股价'),{'purpose':'quotes','subject':'贵州茅台'})
        self.assertEqual(market_question('BABA 最新股价')['subject'],'阿里巴巴')
        self.assertEqual(market_question('今天有什么财经新闻')['subject'],'财经')
        self.assertEqual(market_question('查看贵州茅台股价')['subject'],'贵州茅台')


class MarketDialogueHTTPTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.server=create_server(port=0,db_path=Path(self.temp.name)/'bank.sqlite',planner=IntentPlanner(ModelConfig()))
        self.transport=SinaTransport();self.server.integrations=Integrations(self.temp.name,self.transport)
        self.thread=threading.Thread(target=self.server.serve_forever,daemon=True);self.thread.start()

    def tearDown(self):
        self.server.shutdown();self.server.server_close();self.thread.join();self.temp.cleanup()

    def call(self,method,path,body=None,token=None):
        conn=http.client.HTTPConnection('127.0.0.1',self.server.server_port,timeout=10)
        headers={'Content-Type':'application/json'}
        if token:headers['Authorization']='Bearer '+token
        conn.request(method,path,json.dumps(body) if body is not None else None,headers)
        reply=conn.getresponse();status=reply.status;value=json.loads(reply.read());conn.close();return status,value

    def test_persistent_dialogue_reuses_subject_replays_once_and_never_changes_ledger(self):
        session=self.call('POST','/api/sessions',{'persona':'C'})[1];token=session['token']
        self.call('PUT','/api/profile',{**session['snapshot']['profile'],'readConsent':True},token)
        before=self.call('GET','/api/state',token=token)[1]
        self.assertEqual(self.call('POST','/api/integrations/markets',{'type':'api','provider':'sina','apiKey':'TEST_PRIVATE_SINA_KEY'},token)[0],200)
        body={'message':'查英伟达股价','requestKey':'market-test-1'}
        status,first=self.call('POST','/api/agent',body,token);self.assertEqual(status,200);self.assertIn('123.45',first['reply'])
        count=len(self.transport.calls)
        replay=self.call('POST','/api/agent',body,token)[1];self.assertTrue(replay['replayed']);self.assertEqual(len(self.transport.calls),count)
        status,second=self.call('POST','/api/agent',{'message':'它有什么最新消息','requestKey':'market-test-2','conversationId':first['conversation']['id'],'conversationVersion':first['conversation']['version']},token)
        self.assertEqual(status,200);self.assertIn('英伟达市场消息',second['reply'])
        self.assertEqual(self.call('GET','/api/state',token=token)[1],before)
        recovered=self.call('GET','/api/conversations/'+first['conversation']['id'],token=token)[1]
        self.assertIn('marketResearch',recovered['currentResult'])
