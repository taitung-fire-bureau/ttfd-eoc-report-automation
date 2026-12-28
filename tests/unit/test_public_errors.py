import io
import json
import logging

import pytest

from backend.utils.public_errors import UserFacingError, public_error
from backend.scripts import board_query, qa_query, run_pipeline, weather_fallback_query

PRIVATE = 'PermissionError: /srv/private/report.sqlite SELECT secret FROM private_table'


@pytest.mark.parametrize('error_type', [PermissionError, ValueError, RuntimeError])
def test_internal_details_only_enter_server_log(error_type, caplog):
    with caplog.at_level(logging.ERROR):
        payload = public_error(error_type(PRIVATE))
    assert payload['errorCode'] == 'INTERNAL_ERROR'
    assert PRIVATE not in json.dumps(payload)
    assert PRIVATE in caplog.text


def test_explicit_business_error_is_public():
    result = public_error(UserFacingError('請填寫來源事件'))
    assert result == {'errorType': 'business', 'errorCode': 'VALIDATION_ERROR', 'error': '請填寫來源事件'}


@pytest.mark.parametrize('module,entry,payload', [(board_query, '_events', {'action': 'events'}),
                                              (weather_fallback_query, '_query', {'item': 'rainfall'})])
def test_python_json_boundary_redacts_internal_errors(monkeypatch, caplog, module, entry, payload):
    def fail(*_args, **_kwargs):
        raise PermissionError(PRIVATE)
    monkeypatch.setattr(module, entry, fail)
    with caplog.at_level(logging.ERROR):
        result = module.handle(payload)
    assert result['ok'] is False
    assert result['errorCode'] == 'INTERNAL_ERROR'
    assert PRIVATE not in json.dumps(result)
    assert PRIVATE in caplog.text


def test_board_json_parse_error_does_not_echo_input(monkeypatch, capsys, caplog):
    monkeypatch.setattr(board_query.sys, 'stdin', io.StringIO(PRIVATE))
    with caplog.at_level(logging.ERROR):
        assert board_query.main() == 0
    result = json.loads(capsys.readouterr().out)
    assert result['errorCode'] == 'INTERNAL_ERROR'
    assert '/srv/private' not in json.dumps(result)


def test_pipeline_ndjson_failure_redacts_exception(monkeypatch, capsys, caplog):
    monkeypatch.setattr(run_pipeline, '_read_json', lambda: {})
    monkeypatch.setattr(run_pipeline, 'configure_logging', lambda: None)
    def fail(*_args, **_kwargs):
        raise PermissionError(PRIVATE)
    monkeypatch.setattr(run_pipeline, 'run_pipeline', fail)
    with caplog.at_level(logging.ERROR):
        assert run_pipeline.main() == 1
    captured = capsys.readouterr()
    result = json.loads(captured.out)
    assert result['event'] == 'error'
    assert result['errorCode'] == 'INTERNAL_ERROR'
    assert PRIVATE not in captured.out
    assert PRIVATE in captured.err or PRIVATE in caplog.text


def test_a3a_permission_error_is_not_business_validation(monkeypatch, caplog):
    from backend.services import emic_a3a_imports
    def fail(*_args, **_kwargs):
        raise PermissionError(PRIVATE)
    monkeypatch.setattr(emic_a3a_imports, 'handle', fail)
    with caplog.at_level(logging.ERROR):
        result = board_query.handle({'action': 'a3a_import'})
    assert result['errorType'] == 'public'
    assert PRIVATE not in json.dumps(result)
    assert PRIVATE in caplog.text


def test_qa_empty_question_has_explicit_business_code(monkeypatch, capsys):
    monkeypatch.setattr(qa_query.sys, 'stdin', io.TextIOWrapper(io.BytesIO(b'{"question":""}'), encoding='utf-8'))
    assert qa_query.main() == 1
    result = json.loads(capsys.readouterr().out)
    assert result['errorType'] == 'business'
    assert result['errorCode'] == 'VALIDATION_ERROR'
    assert result['error'] == '請輸入問題。'
