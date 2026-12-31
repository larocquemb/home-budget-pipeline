import pytest
from fastapi.testclient import TestClient
from home_budget_pipeline.web.receipt_app import app,query_service,BASE_PATH
from home_budget_pipeline.web.receipt_review import ReviewConflict
from home_budget_pipeline.web.receipt_review_html import control

URL=f'{BASE_PATH}/api/receipts/{"a"*64}/review'
HEADERS={'X-Forwarded-User':'reviewer','X-Forwarded-Email':'reviewer@example.com','X-Ledger-Action':'receipt-review'}


class Service:
    failure=None
    calls=[]
    def receipt_review(self,sha):
        return {'version':'b'*64,'status':'unreviewed','approved':False}
    def save_receipt_review(self,sha,version,approved,**actor):
        if self.failure:raise self.failure
        self.calls.append((sha,version,approved,actor))
        return {'version':version,'status':'approved' if approved else 'unreviewed','approved':approved}


@pytest.fixture
def client():
    service=Service();service.calls=[]
    app.dependency_overrides[query_service]=lambda:service
    try:
        with TestClient(app) as http:yield http,service
    finally:app.dependency_overrides.clear()


def test_review_requires_authentication_and_explicit_action(client):
    http,service=client;data={'approved':True,'expected_version':'b'*64}
    assert http.get(URL).status_code==401
    assert http.post(URL,json=data).status_code==401
    assert http.post(URL,json=data,headers={'X-Forwarded-User':'reviewer'}).status_code==403
    assert not service.calls
    assert http.get(URL,headers=HEADERS).json()['approved'] is False
    assert http.post(URL,json=data,headers=HEADERS).status_code==200
    assert service.calls==[('a'*64,'b'*64,True,{'actor_user':'reviewer','actor_email':'reviewer@example.com'})]


def test_review_reports_stale_versions_and_missing_records(client):
    http,service=client
    service.failure=ReviewConflict('Details changed')
    assert http.post(URL,json={'approved':True,'expected_version':'b'*64},headers=HEADERS).status_code==409
    service.failure=LookupError('Inactive receipt')
    assert http.post(URL,json={'approved':True,'expected_version':'b'*64},headers=HEADERS).status_code==404
    assert http.post(URL.replace('a'*64,'bad'),json={'approved':True,'expected_version':'b'*64},headers=HEADERS).status_code==422


def test_actions_control_waits_for_recorded_state_and_keeps_warnings_independent():
    html=control('a'*64,BASE_PATH)
    assert '<h2>Actions</h2>' in html and 'Reviewed and approved' in html
    assert 'type="checkbox" name="approved" disabled' in html
    assert 'Extraction and reconciliation warnings remain visible' in html
    assert 'receipt-details-changed' in html
