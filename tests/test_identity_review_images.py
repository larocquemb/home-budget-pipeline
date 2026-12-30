"""Identity review reads hash-verified TIFFs and configured electronic sources."""
import hashlib
from PIL import Image
from home_budget_pipeline.receipt_shared_evidence import render_images


def test_tiff_source_is_rendered_without_modifying_original(tmp_path):
    source=tmp_path/'original.tif';Image.new('RGB',(32,16),'white').save(source)
    digest=hashlib.sha256(source.read_bytes()).hexdigest()
    images,errors=render_images({'documents':[{'id':1,'source_reference':source.name,'source_sha256':digest}],'geometry':[]},root=tmp_path)
    assert len(images)==1 and not errors
    assert hashlib.sha256(source.read_bytes()).hexdigest()==digest


def test_electronic_namespace_uses_only_configured_root(tmp_path,monkeypatch):
    scanned=tmp_path/'scanned';scanned.mkdir();electronic=tmp_path/'electronic';electronic.mkdir()
    source=electronic/'original.png';Image.new('RGB',(32,16),'white').save(source)
    digest=hashlib.sha256(source.read_bytes()).hexdigest()
    monkeypatch.setenv('RECEIPT_SOURCE_ROOT',str(scanned));monkeypatch.setenv('ELECTRONIC_RECEIPT_SOURCE_ROOT',str(electronic))
    doc={'id':1,'source_reference':'electronic/original.png','source_sha256':digest}
    images,errors=render_images({'documents':[doc],'geometry':[]},root=scanned)
    assert len(images)==1 and not errors
    outside=tmp_path/'outside.png';Image.new('RGB',(32,16),'white').save(outside)
    (electronic/'escape.png').symlink_to(outside)
    images,errors=render_images({'documents':[{**doc,'source_reference':'electronic/escape.png'}],'geometry':[]},root=scanned)
    assert not images and errors[0]['reason']=='outside_receipt_root'
