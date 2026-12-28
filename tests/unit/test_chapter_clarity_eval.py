from backend.scripts.eval_chapter_clarity import evaluate_case
from backend.services.chapter_review import review_chapters, SYSTEM


def test_no_model_or_no_findings_is_not_detection():
    case={'kind':'defect','target_lines':[3]}
    assert not evaluate_case(case,{'status':'unavailable'})['passed']
    assert not evaluate_case(case,{'status':'completed','chapters':[{'score':0.6,'findings':[]}]})['passed']


def test_wrong_location_or_high_score_fails():
    case={'kind':'defect','target_lines':[3]}
    for score,line in [(0.6,4),(0.9,3)]:
        assert not evaluate_case(case,{'status':'completed','chapters':[{'score':score,'findings':[{'line':line}]}]})['passed']


def test_normal_with_unnecessary_suggestion_is_false_alarm():
    verdict=evaluate_case({'kind':'normal'},{'status':'completed','chapters':[{'score':0.9,'findings':[{'line':3}]}]})
    assert verdict['outcome']=='false_alarm'


def test_experimental_prompt_does_not_replace_production_prompt():
    def caller(system,prompt):
        assert system=='candidate'
        return '{"chapters":[{"id":"C1","score":0.9,"findings":[]}]}'
    result=review_chapters('## 章節\n無。',caller=caller,evaluation_prompt='candidate')
    assert result['version']=='chapter-clarity-experimental'
    from backend.services.chapter_review import SYSTEM as after
    assert after==SYSTEM
