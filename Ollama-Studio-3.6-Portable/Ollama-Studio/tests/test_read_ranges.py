import json
from pathlib import Path
import tempfile
import unittest
from workspace_tools import Workspace
from agent_engine import Conversation

class ReadRangesTests(unittest.TestCase):
    def test_small_ranges_do_not_skip_characters(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)/'project';root.mkdir()
            content='0123456789'*700
            (root/'large.txt').write_text(content)
            ws=Workspace(root,Path(d)/'state')
            text='';offset=0
            while offset is not None:
                part=ws.execute('read_file',{'path':'large.txt','offset':offset,'limit':1000})
                text+=part['text'];offset=part['next_offset']
            self.assertEqual(text,content)
    def test_compacted_read_points_to_next_unseen_character(self):
        read={'ok':True,'verified':True,'path':'large.txt','text':'z'*10000,'offset':400,'chars':20000,'next_offset':10400}
        conversation=Conversation('Agent system',{'role':'user','content':'Review file'},[])
        conversation.rounds=[[{'role':'tool','tool_name':'read_file','content':json.dumps(read)}]]
        messages,estimate=conversation.fit(2048,512,[],lambda event:None)
        result=json.loads(next(m['content'] for m in messages if m['role']=='tool'))
        self.assertEqual(result['next_offset'],1600)
        self.assertEqual(result['text'], 'z' * 1200)
        self.assertIn('limit:1000',result['_context_note'])
        self.assertFalse(result['complete'])
