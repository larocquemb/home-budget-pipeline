"""Preview orientation and source invariance, using synthetic printed scans."""
import hashlib
import io

import pytest
from PIL import Image,ImageDraw,ImageFont

from home_budget_pipeline.receipts.deskew import estimate
from home_budget_pipeline.web import app as web


def printed_scan(angle):
    page=Image.new('RGB',(650,1000),'white')
    draw=ImageDraw.Draw(page);font=ImageFont.load_default(size=18)
    for row in range(30):
        draw.text((50,35+row*29),f'Example product {row:02d}    $12.34',fill='black',font=font)
    return page.rotate(angle,expand=True,fillcolor='white')


@pytest.mark.parametrize('kind,mime',[('pdf','application/pdf'),('png','image/png'),('tif','image/tiff')])
def test_preview_levels_tilted_text_without_changing_the_original(tmp_path,monkeypatch,kind,mime):
    source=tmp_path/f'scan.{kind}'
    page=printed_scan(-5)
    if kind=='pdf':page.save(source,'PDF',resolution=144)
    else:page.save(source)
    before=hashlib.sha256(source.read_bytes()).hexdigest()
    monkeypatch.setattr(web,'RECEIPT_SOURCE_ROOT',tmp_path.resolve())
    evidence={'id':4,'source_reference':source.name,'source_sha256':before,'mime_type':mime}
    class Service:
        def receipt_evidence(self,_):return evidence
    response=web.receipt_preview_image(4,0,Service(),{})
    with Image.open(io.BytesIO(response.body)) as preview:
        assert preview.format=='PNG'
        assert abs(estimate(preview)['angle_degrees'])<=.3
    assert hashlib.sha256(source.read_bytes()).hexdigest()==before
    document=web.receipt_document(4,Service(),{})
    assert str(document.path)==str(source.resolve())
    html=web._receipt_preview_html(4,evidence)
    assert 'preview?v=deskew-v1' in html and 'Open original receipt' in html
