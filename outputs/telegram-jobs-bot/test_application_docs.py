import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
import application_docs
import browsing

class DocumentsTest(unittest.TestCase):
    def manifest(self, count=8, total=9):
        terms=[str(i) for i in range(total)]
        return {'metrics': {'terms_in_jd':terms,'before':terms[:count], 'after':terms[:count], 'cover':terms[:count], 'summary_before':[], 'summary_after':['0'], 'unconfirmed':terms[count:]}}

    def test_cv_eight_of_nine_does_not_pass_ninety(self):
        ok, reason=application_docs.quality(self.manifest(), 'cv')
        self.assertFalse(ok)
        self.assertIn('90%',reason)

    def test_cover_threshold_uses_unrounded_fraction(self):
        self.assertFalse(application_docs.quality(self.manifest(2,3),'cover')[0])
        self.assertTrue(application_docs.quality(self.manifest(7,10),'cover')[0])

    def test_unknown_denominator_is_not_one_hundred(self):
        self.assertFalse(application_docs.quality(self.manifest(0,0),'cv')[0])

    def test_no_change_does_not_resend_cv(self):
        m=self.manifest(10,10)
        m['metrics']['summary_after']=[]
        self.assertFalse(application_docs.quality(m,'cv')[0])

    def test_separate_cover_callback(self):
        row={'id':'example','data':'{}'}
        with patch.object(browsing,'rows',return_value=[row]), patch.object(application_docs,'request') as request:
            browsing.callback(SimpleNamespace(ROOT=Path('/tmp')),{},lambda *a,**k:None,'browse:cover:collection:0',1)
            self.assertEqual(request.call_args.kwargs['kind'],'cover')

    def test_card_does_not_score_metadata_only(self):
        self.assertIn('недостаточно данных',application_docs.card_metrics({'stack':'React'}))

    def test_metrics_does_not_invent_improvement(self):
        m={'company':'Example','role':'Frontend','metrics':{'terms_in_jd':['React','Vue'],'before':['React'],'after':['React'],'summary_before':[],'summary_after':['React'],'cover':['React'],'unconfirmed':['Vue']}}
        text=application_docs.metrics_message(m)
        self.assertIn('50.0% → 50.0%',text)
        self.assertIn('Vue',text)
        self.assertIn('не оценка ATS',text)

    def test_docs_callback_requests_documents_without_changing_decision(self):
        row={'id':'example','data':json.dumps({'company':'Example','role':'Frontend'})}
        with patch.object(browsing,'rows',return_value=[row]), patch.object(application_docs,'request') as request, patch.object(browsing.digest,'set_decision') as mark:
            bot=SimpleNamespace(ROOT=Path('/tmp'))
            browsing.callback(bot,{},lambda *a,**k:None,'browse:docs:collection:0',1)
            request.assert_called_once()
            mark.assert_not_called()

    def test_missing_body_does_not_generate(self):
        with patch.object(application_docs,'read',return_value='<html>Enable JavaScript</html>'):
            with self.assertRaises(ValueError):
                application_docs.description({'url':'https://example.com/job'})

    def test_closed_body_does_not_generate(self):
        with patch.object(application_docs,'read',return_value='Job not found '+('responsibilities '*50)):
            with self.assertRaises(ValueError):
                application_docs.description({'url':'https://example.com/job'})

    def test_supplied_jd_is_reused_without_network(self):
        jd='Responsibilities: Angular and TypeScript. '*30
        with patch.object(application_docs,'read',side_effect=AssertionError('Network not needed')):
            self.assertEqual(application_docs.description({'description':jd}),jd)

if __name__=='__main__': unittest.main()
