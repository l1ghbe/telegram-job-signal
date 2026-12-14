import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch
import zipfile
from xml.sax.saxutils import escape

import browsing
import cv_extract
import cv_pipeline
import cv_scoring
import digest
import matching
import product
import profiles


TEXT = 'React TypeScript REST experience. Built reliable accessible interfaces. ' * 3
JD = 'Requirements: React TypeScript REST GraphQL. ' + 'Build reliable web interfaces. ' * 15


def pdf(text=TEXT):
    text = text.replace('\\', '\\\\').replace('(', '\\(').replace(')', '\\)')
    content = ('BT /F1 10 Tf 50 700 Td (' + text + ') Tj ET').encode('ascii')
    objects = [b'<< /Type /Catalog /Pages 2 0 R >>', b'<< /Type /Pages /Kids [3 0 R] /Count 1 >>',
               b'<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 5 0 R >> >> /Contents 4 0 R >>',
               b'<< /Length ' + str(len(content)).encode() + b' >>\nstream\n' + content + b'\nendstream',
               b'<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>']
    out = bytearray(b'%PDF-1.4\n')
    offsets = [0]
    for index, obj in enumerate(objects, 1):
        offsets.append(len(out)); out.extend(str(index).encode() + b' 0 obj\n' + obj + b'\nendobj\n')
    start = len(out)
    out.extend(b'xref\n0 6\n0000000000 65535 f \n')
    for offset in offsets[1:]:
        out.extend(('%010d 00000 n \n' % offset).encode())
    out.extend(('trailer\n<< /Size 6 /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF' % start).encode())
    return bytes(out)


def docx(text=TEXT):
    out = io.BytesIO()
    with zipfile.ZipFile(out, 'w', compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr('word/document.xml', '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body><w:p><w:r><w:t>' + escape(text) + '</w:t></w:r></w:p></w:body></w:document>')
    return out.getvalue()


class ExtractionTests(unittest.TestCase):
    def test_pdf_and_docx_text_is_extracted_without_fabrication(self):
        for data, suffix in ((pdf(), '.pdf'), (docx(), '.docx')):
            text = cv_extract.extract(data, suffix)
            self.assertIn('React TypeScript REST', text)
            self.assertNotIn('GraphQL', text)

    def test_scans_and_oversized_archives_are_explicit_errors(self):
        with self.assertRaises(cv_extract.ExtractionError) as error:
            cv_extract.extract(pdf(''), '.pdf')
        self.assertEqual(error.exception.code, 'no_text')
        with self.assertRaises(cv_extract.ExtractionError) as error:
            cv_extract.extract(docx('x' * 8000001), '.docx')
        self.assertEqual(error.exception.code, 'too_complex')

    def test_subprocess_cleans_private_input_even_on_failure(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            self.assertIn('TypeScript', cv_pipeline.parse(pdf(), 'CV.pdf', root))
            self.assertEqual(list(root.iterdir()), [])
            with self.assertRaises(cv_pipeline.ParseError):
                cv_pipeline.parse(b'invalid', 'CV.pdf', root)
            self.assertEqual(list(root.iterdir()), [])


class CurrentCVTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.sender = Mock(return_value=dict(message_id=7))
        self.app = product.App(self.root, 'test', sender=self.sender, sources=[])
        for uid in (101, 202):
            self.app.store.ensure(uid)
            self.app.store.update(uid, roles=['React'], paused=False, delivery_all_day=True)

    def tearDown(self):
        self.app.ack_pool.shutdown(wait=True)
        self.temp.cleanup()

    def upload(self, uid, file_id='cv-a'):
        self.app.store.set_cv(uid, dict(file_id=file_id, unique_id=file_id, name='CV.pdf', size=len(pdf())))
        return self.app.store.get(uid)['cv']

    def process(self, uid, text=TEXT):
        with patch.object(cv_pipeline, 'download', return_value=pdf(text)):
            self.assertTrue(cv_pipeline.process(self.app, uid))

    def seed(self, uid):
        root = self.app.store.account_root(uid)
        digest.ingest(root, dict(id='seed', checked_at=profiles.now(), multiuser=True, jobs=[dict(
            company='Example', role='React Developer', location='Remote Poland', format='remote',
            url='https://example.test/role', description=JD, published_at=profiles.now())]))
        with digest.connect(root) as db:
            rows = db.execute('SELECT * FROM vacancies').fetchall()
        return browsing.create(root, rows)

    def test_manual_search_with_current_cv_opens_already_notified_unseen_card(self):
        self.upload(101)
        self.process(101)
        self.seed(101)
        root = self.app.store.account_root(101)
        with digest.connect(root) as db:
            db.execute("UPDATE vacancies SET sent_at=?", (profiles.now(),))
        self.assertIsNone(self.app.deliver(101))
        self.assertEqual(self.app.deliver(101, manual=True), 1)
        self.assertIn('📑 Вакансия 1 из 1', self.sender.call_args.kwargs['text'])
        self.assertIn('75% (3/4)', self.sender.call_args.kwargs['text'])
        self.assertEqual(self.sender.call_args.kwargs['chat_id'], 101)
        self.assertIsNone(self.app.deliver(101, manual=True))

    def test_current_upload_is_parsed_scored_then_shown(self):
        self.upload(101)
        cid = self.seed(101)
        self.assertIsNone(self.app.deliver(101, manual=True))
        self.process(101)
        self.assertEqual(self.app.deliver(101, manual=True), 1)
        ctx, config = self.app.context(101)
        browsing.show(ctx, config, self.sender, cid, 0, None)
        self.assertIn('75% (3/4)', self.sender.call_args.kwargs['text'])
        self.assertIn('GraphQL', self.sender.call_args.kwargs['text'])

    def test_replacement_invalidates_old_score_and_identical_upload_gets_new_version(self):
        first = self.upload(101)
        self.process(101)
        cid = self.seed(101)
        ctx, config = self.app.context(101)
        browsing.show(ctx, config, self.sender, cid, 0, None)
        self.assertIn('75%', self.sender.call_args.kwargs['text'])
        second = self.upload(101, 'cv-b')
        ctx, config = self.app.context(101)
        self.assertFalse(hasattr(ctx, 'CV_FACTS'))
        browsing.show(ctx, config, self.sender, cid, 0, None)
        self.assertNotIn('75%', self.sender.call_args.kwargs['text'])
        self.process(101, TEXT + ' GraphQL')
        ctx, config = self.app.context(101)
        browsing.show(ctx, config, self.sender, cid, 0, None)
        self.assertIn('100%', self.sender.call_args.kwargs['text'])
        self.assertNotEqual(profiles.cv_ref(first), profiles.cv_ref(second))
        third = self.upload(101, 'cv-b')
        self.assertNotEqual(profiles.cv_ref(second), profiles.cv_ref(third))

    def test_late_old_parser_result_cannot_overwrite_replacement(self):
        self.upload(101)
        def delayed(*args):
            self.upload(101, 'cv-b')
            return TEXT
        with patch.object(cv_pipeline, 'download', return_value=pdf()), patch.object(cv_pipeline, 'parse', side_effect=delayed):
            self.assertFalse(cv_pipeline.process(self.app, 101))
        current = self.app.store.get(101)['cv']
        self.assertEqual(current['file_id'], 'cv-b')
        self.assertEqual(self.app.store.cv_analysis(101, current)['state'], 'pending')
        self.assertFalse((self.app.store.account_root(101) / '.cv-analysis.json').exists())

    def test_analysis_is_private_and_never_uses_another_account(self):
        self.upload(101)
        self.upload(202)
        self.process(101)
        a = self.app.store.account_root(101) / '.cv-analysis.json'
        b = self.app.store.account_root(202) / '.cv-analysis.json'
        b.write_bytes(a.read_bytes())
        ctx, _ = self.app.context(202)
        self.assertFalse(hasattr(ctx, 'CV_FACTS'))
        self.assertEqual(a.stat().st_mode & 0o777, 0o600)

    def test_removal_deletes_analysis_and_cannot_reactivate_legacy_owner_cv(self):
        (self.root / '.owner-migrated').write_text('101')
        self.upload(101)
        self.process(101)
        (self.app.store.account_root(101) / 'cv-facts.json').write_text(json.dumps(dict(summary='Old private CV', skills=[], roles=[])))
        self.app.store.set_cv(101, None)
        self.assertFalse((self.app.store.account_root(101) / '.cv-analysis.json').exists())
        ctx, _ = self.app.context(101)
        self.assertFalse(ctx.OWNER_DOCUMENTS)
        self.assertFalse(hasattr(ctx, 'CV_FACTS'))

    def test_change_during_pre_delivery_scoring_cancels_publication(self):
        self.upload(101)
        self.process(101)
        self.seed(101)
        def score(*args, **kwargs):
            self.upload(101, 'cv-b')
            return args[2]
        with patch.object(cv_scoring, 'prepare', side_effect=score), patch.object(browsing, 'publish') as publish:
            self.app.deliver(101, manual=True)
            publish.assert_not_called()

    def test_waiting_card_is_not_marked_viewed(self):
        self.upload(101)
        cid = self.seed(101)
        ctx, config = self.app.context(101)
        browsing.show(ctx, config, self.sender, cid, 0, None)
        self.assertIn('Разбираю текущую версию CV', self.sender.call_args.kwargs['text'])
        with digest.connect(ctx.ROOT) as db:
            self.assertIsNone(db.execute('SELECT viewed_at FROM vacancies').fetchone()[0])

    def test_error_response_goes_only_to_the_file_owner_and_does_not_store_exception_text(self):
        cv = self.upload(101)
        with patch.object(cv_pipeline, 'download', side_effect=RuntimeError('PRIVATE-CV-CONTENT')):
            self.assertFalse(cv_pipeline.process(self.app, 101))
        self.assertEqual(self.sender.call_args.kwargs['chat_id'], 101)
        state = self.app.store.cv_analysis(101, cv)
        self.assertEqual(state['state'], 'error')
        self.assertNotIn('PRIVATE-CV-CONTENT', json.dumps(state))

    def test_account_without_parsed_cv_never_falls_back_to_global_owner_source(self):
        self.seed(202)
        ctx, config = self.app.context(202)
        with digest.connect(ctx.ROOT) as db:
            cid = db.execute('SELECT id FROM collections').fetchone()[0]
        with patch('application_docs.card_metrics', side_effect=AssertionError('Must not read owner CV')):
            browsing.show(ctx, config, self.sender, cid, 0, None)
        self.assertIn('загрузи CV', self.sender.call_args.kwargs['text'])


if __name__ == '__main__':
    unittest.main()
