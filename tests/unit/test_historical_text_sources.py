import pytest
from backend.scripts.audit_historical_text_sources import verify_links


@pytest.mark.parametrize('mode,expected', [('ok', 'matched'), ('wrong_field', 'mismatch'), ('wrong_id', 'mismatch'), ('duplicate', 'mismatch'), ('missing', 'missing')])
def test_verifier_checks_field_identity_not_just_equal_text(mode, expected):
    tables = {'shelter': [{'id': 1, 'house': '甲', 'country': '甲'}]}
    source = {'source_record_id': 'shelter#1', 'source_field': 'shelter.house'}
    if mode == 'wrong_field': source['source_field'] = 'shelter.country'
    if mode == 'wrong_id': source['source_record_id'] = 'shelter#2'
    if mode == 'duplicate': tables['shelter'] *= 2
    state = {'shelter_rows': [{'收容場所': '甲'}], '_value_source_registry': {} if mode == 'missing' else {'shelter_rows|0|收容場所': source}}
    result = verify_links(tables, state)
    assert result[expected] == 1
    assert sum(result[k] for k in ('matched', 'missing', 'mismatch')) == 1


def test_water_join_must_point_to_named_unit():
    tables = {'unit': [{'id': 1, 'unit': '甲處'}], 'water': [{'id': 2, 'unit_id': 9}]}
    state = {'water_facility': [{'單位別': '甲處'}], '_value_source_registry': {
        'water_facility|0|單位別': {'source_field': 'unit.unit', 'source_record_id': 'unit#1',
                                  'joined_from': {'source_record_id': 'water#2'}}}}
    assert verify_links(tables, state)['mismatch'] == 1


def test_real_save_and_read_roundtrip_preserves_text_provenance(tmp_path, monkeypatch):
    from backend.scripts.audit_historical_text_sources import verify_saved_alignment
    production = tmp_path / 'must-not-be-created.sqlite'
    monkeypatch.setenv('EOC_SQLITE_PATH', str(production))
    state = {'water_facility': [{'單位別': '甲供水處', '影響戶數': '1', '已修復': '1', '待修復': '0', '說明': '已修復'}],
             '_value_source_registry': {'water_facility|0|單位別': {
                 'source_system': 'TEST', 'source_record_id': 'unit#1', 'source_field': 'unit.unit'}}}
    result = verify_saved_alignment(state)
    assert result['status'] == 'matched'
    assert result['counts']['structured_text'] == 1
    assert result['chapters'] == 8
    assert not production.exists()
