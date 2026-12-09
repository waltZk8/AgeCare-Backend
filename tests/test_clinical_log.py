import io
import unittest
import zipfile
from datetime import date, datetime, timezone, timedelta
from uuid import uuid4
from unittest.mock import AsyncMock, patch
from sqlalchemy import delete, select
from pypdf import PdfWriter
import test_shared_care as shared
picture = shared.picture
from app.models.patient_member import PatientMember


def pdf(encrypted=False):
    out = io.BytesIO()
    writer = PdfWriter()
    writer.add_blank_page(width=100, height=100)
    if encrypted:
        writer.encrypt('synthetic')
    writer.write(out)
    return out.getvalue()


def docx(extra=None):
    out = io.BytesIO()
    with zipfile.ZipFile(out, 'w', zipfile.ZIP_DEFLATED) as z:
        z.writestr('[Content_Types].xml', '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/></Types>')
        z.writestr('_rels/.rels', '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="r1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/></Relationships>')
        z.writestr('word/document.xml', '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body/></w:document>')
        for key, value in (extra or {}).items():
            z.writestr(key, value)
    return out.getvalue()


class ClinicalLogTests(unittest.IsolatedAsyncioTestCase):
    password = 'synthetic-unusable-password-hash'
    asyncSetUp = shared.SharedCareTests.asyncSetUp
    asyncTearDown = shared.SharedCareTests.asyncTearDown
    headers = shared.SharedCareTests.headers

    async def create(self, role='family', kind='control', day='2026-12-01', legacy=False):
        body = {'control_date':day, 'notes':'Registro QA'}
        if not legacy:
            body['kind'] = kind
        return await self.client.post(self.path+'/controls', headers=self.headers(role), json=body)

    async def attach(self, record, raw=None, name='documento.pdf', role='family', version=1, client=None):
        return await self.client.post(self.path+f'/controls/{record}/attachments', headers={**self.headers(role), 'Content-Type':'application/octet-stream'},
            params={'filename':name, 'version':version, 'client_id':str(client or uuid4())}, content=pdf() if raw is None else raw)

    async def test_d2_order_filter_author_and_legacy(self):
        a=await self.create(legacy=True, day='2026-11-01')
        b=await self.create('doctor', kind='note')
        self.assertEqual(b.status_code,201,b.text)
        feed=(await self.client.get(self.path+'/controls?journal=true',headers=self.headers('elder'))).json()
        self.assertTrue(feed['clinical_log'])
        self.assertEqual([r['control_id'] for r in feed['items']],[b.json()['control_id'],a.json()['control_id']])
        self.assertEqual(feed['items'][0]['author_name'], self.users['doctor'].full_name)
        filtered=(await self.client.get(self.path+'/controls?journal=true&kind=note',headers=self.headers('doctor'))).json()
        self.assertEqual(len(filtered['items']),1)
        legacy=(await self.client.get(self.path+'/controls',headers=self.headers('elder'))).json()
        self.assertEqual([r['control_id'] for r in legacy['items']],[a.json()['control_id']])
        self.assertFalse(legacy['items'][0]['can_edit'])

    async def test_d2_authorship_conflicts_and_owner_delete(self):
        row=(await self.create('doctor')).json()
        url=self.path+'/controls/'+row['control_id']
        body={'control_date':'2026-12-01','notes':'Editado QA','version':1}
        self.assertEqual((await self.client.patch(url,headers=self.headers('caregiver'),json=body)).status_code,403)
        changed=await self.client.patch(url,headers=self.headers('doctor'),json=body)
        self.assertEqual(changed.status_code,200,changed.text)
        self.assertEqual(changed.json()['edited_by'], self.users['doctor'].full_name)
        self.assertIsNotNone(changed.json()['edited_at'])
        self.assertEqual((await self.client.patch(url,headers=self.headers('doctor'),json=body)).status_code,409)
        self.assertEqual((await self.client.delete(url+'?version=2',headers=self.headers('caregiver'))).status_code,403)
        self.assertEqual((await self.client.delete(url+'?version=2',headers=self.headers('family'))).status_code,204)

    async def test_d2_only_controls_invalidate_and_enter_calendar(self):
        with patch('app.features.shared_care.notify_agenda_changed',new_callable=AsyncMock) as hint:
            a=await self.create(kind='note')
            self.assertEqual(a.status_code,201,a.text)
            self.assertEqual(hint.await_count,0)
            row=(await self.create(kind='control')).json()
            self.assertEqual(hint.await_count,1)
            url=self.path+'/controls/'+a.json()['control_id']
            self.assertEqual((await self.client.patch(url,headers=self.headers('family'),json={'control_date':'2026-12-01','notes':'Ahora control','kind':'control','version':1})).status_code,200)
            self.assertEqual(hint.await_count,2)
        from app.models.shared_care import CareControl
        async with self.sessions() as db:
            record=await db.get(CareControl, __import__('uuid').UUID(row['control_id']))
            record.author_id=None
            await db.commit()
        feed=(await self.client.get(self.path+'/controls?journal=true',headers=self.headers('elder'))).json()
        self.assertIsNone(next(r for r in feed['items'] if r['control_id']==row['control_id'])['author_name'])

    async def test_d2_attachments_roundtrip_access_and_cascade(self):
        record=(await self.create()).json()['control_id']
        client=uuid4()
        up=await self.attach(record,name='../../Informe de prueba.pdf',client=client)
        self.assertEqual(up.status_code,201,up.text)
        item=up.json(); self.assertNotIn('/',item['filename'])
        repeated=await self.attach(record,name='../../Informe de prueba.pdf',client=client)
        self.assertEqual(repeated.json()['attachment_id'],item['attachment_id'])
        url=self.path+f"/controls/{record}/attachments/{item['attachment_id']}"
        for role in ['family','caregiver','doctor','elder']:
            result=await self.client.get(url,headers=self.headers(role))
            self.assertEqual(result.status_code,200)
            self.assertEqual(result.content,pdf())
            self.assertEqual(result.headers['cache-control'],'private, no-store')
            self.assertTrue(result.headers['content-disposition'].startswith('attachment;'))
        self.assertEqual((await self.client.get(url,headers=self.headers('outsider'))).status_code,403)
        self.assertEqual((await self.attach(record,role='doctor')).status_code,403)
        async with self.sessions() as db:
            await db.execute(delete(PatientMember).where(PatientMember.patient_id==self.patient.id,PatientMember.user_id==self.users['doctor'].id)); await db.commit()
        self.assertEqual((await self.client.get(url,headers=self.headers('doctor'))).status_code,403)
        self.assertEqual((await self.client.delete(self.path+f'/controls/{record}?version=2',headers=self.headers('family'))).status_code,204)
        from app.models.shared_care import ControlAttachment
        async with self.sessions() as db:
            self.assertIsNone(await db.scalar(select(ControlAttachment)))

    async def test_caregiver_cannot_attach_to_own_text_record(self):
        created = await self.create(role='caregiver')
        self.assertEqual(created.status_code, 201, created.text)
        record = created.json()['control_id']
        result = await self.attach(record, role='caregiver')
        self.assertEqual(result.status_code, 403, result.text)
        listing = await self.client.get(self.path + f'/controls/{record}/attachments',
                                        headers=self.headers('caregiver'))
        self.assertEqual(listing.status_code, 200)
        self.assertFalse(listing.json()['can_edit'])

    async def test_d2_false_types_macros_encryption_and_bomb(self):
        record=(await self.create()).json()['control_id']
        cases=[(b'fake','x.pdf'),(pdf(True),'x.pdf'),(pdf(),'x.doc'),(docx({'word/vbaProject.bin':b'fake'}),'x.docx'),
               (docx({'word/bomb.txt':b'x'*(8*1024*1024)}),'x.docx'),(docx({'../escape':b'bad'}),'x.docx'),(pdf(),'x.docx')]
        for raw,name in cases:
            from app.core.rate_limit import _hits
            _hits.clear()
            result=await self.attach(record,raw,name)
            self.assertEqual(result.status_code,422,(name,result.text))

    async def test_documents_are_grouped_and_request_retries_keep_one_record(self):
        request = str(uuid4())
        url = self.path + '/controls'
        body = {'control_date': '2026-12-08', 'notes': 'Examen QA', 'kind': 'exam'}
        for _ in range(2):
            result = await self.client.post(url, json=body, headers=self.headers('doctor'),
                                            params={'document_request_id': request})
            self.assertEqual(result.status_code, 201, result.text)
            self.assertEqual(result.json()['control_id'], request)
        upload_id = uuid4()
        padded = pdf() + b'\x00\x00\r\n' * 50
        first = await self.attach(request, padded, role='doctor', client=upload_id)
        self.assertEqual(first.status_code, 201, first.text)
        repeat = await self.attach(request, padded, role='doctor', client=upload_id)
        self.assertEqual(repeat.json()['attachment_id'], first.json()['attachment_id'])
        feed = await self.client.get(url, headers=self.headers('caregiver'), params={'documents': True})
        self.assertEqual(feed.status_code, 200, feed.text)
        items = feed.json()['items']
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]['attachments'][0]['attachment_id'], first.json()['attachment_id'])
        self.assertFalse(items[0]['can_edit'])
        for role in ('elder', 'outsider'):
            denied = await self.client.get(url, headers=self.headers(role), params={'documents': True})
            self.assertEqual(denied.status_code, 403)

    async def test_pdf_trailing_window_does_not_allow_scripts(self):
        record = (await self.create()).json()['control_id']
        bad = await self.attach(record, pdf() + b'x' * 1024)
        self.assertEqual(bad.status_code, 422)
        writer = PdfWriter()
        writer.add_blank_page(width=100, height=100)
        writer.add_js('void 0')
        out = io.BytesIO()
        writer.write(out)
        active = await self.attach(record, out.getvalue() + b'padding')
        self.assertEqual(active.status_code, 422)
        self.assertEqual(active.json()['error']['code'], 'CLINICAL_PDF_ACTIVE')

    async def test_d2_valid_docx_and_recoded_image(self):
        record=(await self.create()).json()['control_id']
        a=await self.attach(record,docx(),'nota.docx')
        self.assertEqual(a.status_code,201,a.text)
        b=await self.attach(record,picture(),'imagen.png',version=2)
        self.assertEqual(b.status_code,201,b.text)
        self.assertEqual(b.json()['media_type'],'image/jpeg')
        self.assertTrue(b.json()['filename'].endswith('.jpg'))

    async def test_d2_stream_and_record_quota(self):
        record=(await self.create()).json()['control_id']
        large=await self.attach(record,b'x'*(5*1024*1024+1))
        self.assertEqual(large.status_code,413)
        for index in range(5):
            from app.core.rate_limit import _hits
            _hits.clear()
            response=await self.attach(record,version=index+1)
            self.assertEqual(response.status_code,201,response.text)
        full=await self.attach(record,version=6)
        self.assertEqual(full.status_code,409,full.text)
        self.assertIn('5 archivos',full.text)

    async def test_d2_circle_and_global_storage_quotas(self):
        from app.models.shared_care import ControlAttachment, CareControl
        from app.models.patient import Patient
        record=(await self.create()).json()['control_id']
        async with self.sessions() as db:
            # Synthetic accounting fixtures avoid allocating 150 MB in a unit test.
            for i in range(10):
                control=CareControl(patient_id=self.patient.id,author_id=self.users['family'].id,control_date=date(2026,12,1),notes='QA')
                db.add(control); await db.flush()
                db.add(ControlAttachment(control_id=control.id,patient_id=self.patient.id,client_id=uuid4(),filename='qa.pdf',media_type='application/pdf',byte_size=5*1024*1024,source_hash='0'*64,content=b'fixture'))
            await db.commit()
        response=await self.attach(record)
        self.assertEqual(response.status_code,409,response.text)
        self.assertIn('50 MB',response.text)
        async with self.sessions() as db:
            other=Patient(id=uuid4(),full_name='Otro QA',birth_date=date(1950,1,1),conditions=[])
            db.add(other); await db.flush()
            await db.execute(__import__('sqlalchemy').update(ControlAttachment).values(patient_id=other.id))
            for i in range(20):
                control=CareControl(patient_id=other.id,author_id=self.users['family'].id,control_date=date(2026,12,1),notes='QA')
                db.add(control); await db.flush()
                db.add(ControlAttachment(control_id=control.id,patient_id=other.id,client_id=uuid4(),filename='qa.pdf',media_type='application/pdf',byte_size=5*1024*1024,source_hash='0'*64,content=b'fixture'))
            await db.commit()
        response=await self.attach(record)
        self.assertEqual(response.status_code,409,response.text)
        self.assertIn('150 MB',response.text)

    async def test_d2_removed_photo_attachment_is_never_listed_or_downloaded(self):
        from app.models.moderation import ModerationRemoval
        record=(await self.create()).json()['control_id']
        result=await self.attach(record,picture(),'qa.png')
        self.assertEqual(result.status_code,201,result.text)
        ident=__import__('uuid').UUID(result.json()['attachment_id'])
        async with self.sessions() as db:
            db.add(ModerationRemoval(item_type='photo',item_id=ident,moderation_item_id=uuid4(),decided_at=datetime.now(timezone.utc)))
            await db.commit()
        url=self.path+f'/controls/{record}/attachments'
        self.assertEqual((await self.client.get(url,headers=self.headers('family'))).json()['items'],[])
        self.assertEqual((await self.client.get(url+'/'+str(ident),headers=self.headers('family'))).status_code,404)

    async def test_d2_pagination_and_legacy_cannot_edit_other_author(self):
        from app.models.shared_care import CareControl
        async with self.sessions() as db:
            for i in range(25):
                db.add(CareControl(patient_id=self.patient.id,author_id=self.users['doctor'].id,control_date=date(2026,11,1),notes=f'QA {i}',kind='exam'))
            await db.commit()
        first=(await self.client.get(self.path+'/controls?journal=true&kind=exam',headers=self.headers('elder'))).json()
        second=(await self.client.get(self.path+'/controls?journal=true&kind=exam&page=2',headers=self.headers('elder'))).json()
        self.assertEqual(len(first['items']),20); self.assertTrue(first['has_more'])
        self.assertEqual(len(second['items']),5); self.assertFalse(second['has_more'])
        self.assertFalse(set(r['control_id'] for r in first['items']) & set(r['control_id'] for r in second['items']))
        ident=first['items'][0]['control_id']
        body={'control_date':'2026-12-01','notes':'Intento antiguo','version':1}
        self.assertEqual((await self.client.patch(self.path+'/controls/'+ident,headers=self.headers('family'),json=body)).status_code,403)
        changed=await self.client.patch(self.path+'/controls/'+ident,headers=self.headers('doctor'),json=body)
        self.assertEqual(changed.status_code,200,changed.text)
        self.assertEqual(changed.json()['kind'],'exam')

    async def test_d2_calendar_contains_only_controls(self):
        day=(datetime.now(timezone.utc)+timedelta(days=1)).date().isoformat()
        control=await self.create(kind='control',day=day)
        note=await self.create(kind='note',day=day)
        result=await self.client.get(self.path+'/reminders',headers=self.headers('family'))
        self.assertEqual(result.status_code,200,result.text)
        entries=result.json()['entries']
        ids=[str(row['id']) for row in entries if row['kind']=='control']
        self.assertIn(control.json()['control_id'],ids)
        self.assertNotIn(note.json()['control_id'],ids)
