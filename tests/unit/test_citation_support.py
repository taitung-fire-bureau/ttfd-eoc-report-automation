import hashlib
import json
import pytest
from backend.services.citation_support import verify_coverage_citations


def fixture():
    body = '社會處收容人數未知。'
    facts = [{'id':'F1','text':'社會處收容人數未知。'}]
    review = {'status':'completed','body_sha256':hashlib.sha256(body.encode()).hexdigest(),'score':1,
              'facts':[{'id':'F1','status':'covered','citations':[{'line':1,'quote':body}]}]}
    return review,body,facts


@pytest.mark.parametrize('relation,score', [('supports',1),('unrelated',0),('contradicts',0),('uncertain',0)])
def test_second_pass_never_promotes_unsupported_claim(relation,score):
    review,body,facts=fixture()
    result=verify_coverage_citations(review,body,facts,caller=lambda *_:json.dumps({'relation':relation,'reason':'比對'}))
    assert result['score']==score
    assert review['score']==1 and review['facts'][0]['status']=='covered'
    assert result['citation_verification']['checks'][0]['raw_response']


@pytest.mark.parametrize('response', ['{}', 'bad json', '{"relation":"supports","reason":""}'])
def test_unavailable_checker_does_not_leave_success_score(response):
    r,b,f=fixture()
    assert verify_coverage_citations(r,b,f,caller=lambda *_:response)['score'] is None


def test_changed_body_not_reused():
    r,b,f=fixture()
    result=verify_coverage_citations(r,b+'已變更',f,caller=lambda *_:pytest.fail('must not call'))
    assert result['score'] is None


def test_exhausted_budget_never_returns_partial_score():
    r,b,f=fixture()
    assert verify_coverage_citations(r,b,f,caller=lambda *_:pytest.fail('must not call'),max_calls=0)['score'] is None


def test_wrong_quote_cannot_reach_semantic_checker():
    r,b,f=fixture()
    r['facts'][0]['citations'][0]['quote']='捏造引用'
    assert verify_coverage_citations(r,b,f,caller=lambda *_:pytest.fail('must not call'))['score'] is None


def test_false_contradiction_is_not_automatically_promoted_to_covered():
    r,b,f=fixture()
    r['facts'][0]['status']='contradicted'
    result=verify_coverage_citations(r,b,f,caller=lambda *_:json.dumps({'relation':'supports','reason':'一致'}))
    assert result['facts'][0]['status']=='uncertain'
    assert result['score']==0
