"""backend/services/board_export.py 單元測試（合成 TSV fixture，無真實災情資料）。

覆蓋：TSV 載入/unescape、事件解析、報次（statusheader 排序）、證據組裝
（災情 as-of-cutoff + dedup、天氣 carry-forward 最新風/雨快照）、HTML 清理。
"""
from __future__ import annotations

import secrets
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote

import pytest

from backend.services import board_export as be

# ── 合成 TSV（鏡像看板匯出結構；值為虛構）──────────────────────────
_FILES = {
    "eventheader.tsv": (
        "id\ttitle\tbegtime\tstatus\tlevel\taddtime\ttop\n"
        "27\t測試颱風災害應變中心\t113年9月29日\tCLOSE\t二級開設\t2024-09-29 07:58:44\tN\n"
        "9\t其他颱風\t108年7月17日\tCLOSE\t二級開設\t2019-07-17 07:58:44\tN\n"
    ),
    "eventtype.tsv": (
        "id\ttype\torders\n"
        "63\t重要即時訊息\t1\n"
        "68\t交通運輸(道路)\t12\n"
        "78\t維生管線(電力)\t3\n"
    ),
    "unit.tsv": (
        "id\tunit\tphone\n"
        "1\t臺東縣政府\t089-000000\n"
        "5\t台灣自來水公司第十區管理處\t089-000000\n"
        "8\t建設處\t089-000000\n"
    ),
    # 災情明細：同 (type,unit) 多筆 → dedup 取最新；含 <br> 與 escape 換行
    "eventdetail.tsv": (
        "id\theader_id\ttype_id\tunit_id\tcontent\taddtime\tuser\n"
        "1\t27\t63\t1\t第一版訊息\t2024-09-29 22:22:00\ta\n"
        "2\t27\t63\t1\t更新版訊息\t2024-09-30 08:00:00\ta\n"
        "3\t27\t68\t8\t道路封閉<br />\\n第二行\t2024-09-30 08:10:00\ta\n"
        "4\t27\t78\t1\t停電\t2024-10-05 00:00:00\ta\n"   # 晚於 cutoff → 不計入
        "5\t9\t63\t1\t別場事件\t2024-09-30 09:00:00\ta\n"  # 別事件 → 不計入
    ),
    # statusheader：報次錨點（依 indate 排序）
    "statusheader.tsv": (
        "id\ttitle\teventheader_id\tindate\n"
        "101\t風雨報(第一報)\t27\t2024-09-29 22:07:07\n"
        "102\t風雨報(第二報)\t27\t2024-09-30 08:22:57\n"  # 只有雨
        "103\t風雨報(第三報)\t27\t2024-09-30 12:00:00\n"  # 只有風
    ),
    "rain.tsv": (
        "id\tstatusheader_id\tunit_id\tarea\tlevel\tquantity\n"
        "1\t101\t1\t蘭嶼鄉\t大雨\t111\n"
        "2\t102\t1\t成功鎮\t豪雨\t130.5\n"
    ),
    "wind.tsv": (
        "id\tstatusheader_id\tunit_id\tarea\tlevel\n"
        "3\t101\t1\t蘭嶼鄉\t平均風力7/陣風10\n"
        "4\t103\t1\t大武鄉\t平均風力4\n"
    ),
    # rescue：出動救災逐鄉鎮；同鄉鎮多 statusheader → 逐鄉鎮 carry-forward 取最新；海巡在 other 自由文字
    "rescue.tsv": (
        "id\tstatusheader_id\tunit_id\tcountry\ttrap\tvictims\twater"
        "\tfire1_p\tfire1_c\tfire2_p\tfire2_c\trescue_p\trescue_c"
        "\tpolice1_p\tpolice1_c\tpolice2_p\tpolice2_c\tfolk_p\tfolk_c\tarmy_p\tarmy_c\tother\n"
        "1\t101\t1\t臺東市\t0\t0\t0\t0\t0\t0\t0\t0\t0\t10\t5\t0\t0\t0\t0\t0\t0\t\n"
        "2\t102\t1\t臺東市\t0\t0\t0\t0\t0\t0\t0\t0\t0\t20\t8\t0\t0\t0\t0\t1\t0\t海巡(3)人、海巡(2)車\n"
        "3\t102\t1\t成功鎮\t0\t0\t0\t0\t0\t0\t0\t0\t0\t5\t3\t0\t0\t0\t0\t0\t0\t\n"
    ),
    # river：河川水位整批快照。sid101 未達警戒佔位（過濾）；sid102 列卑南溪+鹿野溪；
    # sid103 只列卑南溪（鹿野溪退出警戒）→ 測 snapshot 不殘留 stale。
    "river.tsv": (
        "id\tstatusheader_id\tunit_id\tname\tstation\tlow\theight\n"
        "1\t101\t4\t水位未達警戒\t\t\t\n"
        "2\t102\t4\t卑南溪\t台東大橋\t27.9\t28.3\n"
        "3\t102\t4\t鹿野溪\t鹿鳴橋\t147.6\t148.1\n"
        "4\t103\t4\t卑南溪\t台東大橋\t30.0\t31.2\n"
    ),
    # stoneyellow：土石流黃色警戒。sid101 未發布佔位（過濾）；sid102 延平鄉。
    "stoneyellow.tsv": (
        "id\tstatusheader_id\tunit_id\tcountry\tvillage\tnumber\n"
        "1\t101\t22\t未發布土石流黃色警戒\t\t\n"
        "2\t102\t22\t延平鄉\t永康村達黃色警戒\t5\n"
    ),
    # stonered：土石流紅色警戒。各自取最新含資料 statusheader（sid103）。
    "stonered.tsv": (
        "id\tstatusheader_id\tunit_id\tcountry\tvillage\tnumber\n"
        "1\t101\t22\t未發布土石流紅色警戒\t\t\n"
        "2\t103\t22\t卑南鄉\t嘉豐村達紅色警戒\t4\n"
    ),
    # evacuation：撤離逐村里。sid101 佔位(country空,過濾)；sid102 臺東市+成功鎮(整批)；
    # sid103 只更新臺東市(部分更新)→ 測逐(鄉鎮,村里)carry-forward：成功鎮不被洗掉、臺東市取最新(不加總)。
    "evacuation.tsv": (
        "id\tstatusheader_id\tunit_id\tcountry\tvillage\tpoint\tpredict\treal\ttotal\tdotime\thouse\tremark\n"
        "1\t101\t1\t\t\t\t\t\t\t\t\t目前無疏散撤離情形\n"
        "2\t102\t1\t臺東市\t馬蘭里\t測試收容所甲\t10\t5\t5\t09-30 08:00\t測試收容所甲\t依親\n"
        "3\t102\t1\t成功鎮\t忠仁里\t\t2\t1\t1\t\t\t自行依親\n"
        "4\t103\t1\t臺東市\t馬蘭里\t測試收容所甲\t10\t8\t10\t09-30 12:00\t測試收容所甲\t\n"
    ),
    # shelter：收容逐處所(20欄)。sid101 佔位；sid102 臺東市測試收容所甲；sid103 同處所更新人數。
    "shelter.tsv": (
        "id\tstatusheader_id\tunit_id\tsen\tcountry\thouse\topenstart\topenend\trepair_time"
        "\trepair_total\trepair_m\trepair_w\taccept_total\taccept_m\taccept_w"
        "\tfood_man\tfood_day\tfood_link\tcontact\tphone\n"
        "1\t101\t24\t\t\t目前尚未開設收容處所。\t\t\t\t\t\t\t\t\t\t\t\t\t\t\n"
        "2\t102\t24\t\t臺東市\t測試收容所甲\t\t\t\t\t\t\t2\t1\t1\t\t\t\t王某\t089-111111\n"
        "3\t103\t24\t\t臺東市\t測試收容所甲\t\t\t\t\t\t\t3\t2\t1\t\t\t\t王某\t089-111111\n"
    ),
    # casualties：人命傷亡逐鄉鎮，整批快照。sid101 佔位(country空,過濾)；
    # sid102/sid103 整批重述；death/missing 空字串→0；snapshot 取最新 sid103。
    "casualties.tsv": (
        "id\tstatusheader_id\tunit_id\tcountry\tdeath\tmissing\tinjured\tremark\n"
        "1\t101\t1\t\t\t\t\t目前無傷亡\n"
        "2\t102\t1\t蘭嶼鄉\t\t\t19\t檢傷三級\n"
        "3\t102\t1\t臺東市\t1\t0\t4\t檢傷一級\n"
        "4\t103\t1\t蘭嶼鄉\t\t\t20\t檢傷更新\n"
        "5\t103\t1\t臺東市\t1\t0\t4\t檢傷一級\n"
    ),
    # mountcontact：登山聯繫單列彙總，整批快照。sid102 有兩列(一完整一全空)→去重取完整。
    "mountcontact.tsv": (
        "id\tstatusheader_id\tunit_id\tadviseout_t\tadviseout_p\tadvisein_t\tadvisein_p"
        "\tcontactouted_t\tcontactouted_p\tcontactouting_t\tcontactouting_p"
        "\tcontactlocal_t\tcontactlocal_p\tcontactno_t\tcontactno_p\n"
        "1\t102\t1\t36\t137\t32\t182\t32\t182\t0\t0\t0\t0\t0\t0\n"
        "2\t102\t1\t\t\t\t\t\t\t\t\t\t\t\t\n"
    ),
    # fisherman：漁工安置單列文字。sid102 全零(→無)；sid103 非零(→敘述字串)。
    "fisherman.tsv": (
        "id\tstatusheader_id\tunit_id\tdotime\tpeople\ttotal\n"
        "1\t102\t1\t113年10月2日12時\t0船0人\t0船0人\n"
        "2\t103\t1\t113年10月2日18時\t1船3人\t2船15人\n"
    ),
    # citycenter：各鄉鎮市應變中心開設層級，整批快照。level1/2/3→一級/二級/三級。
    # sid102 兩列(一完整一全空)→取已開設最多；level1 含全形 num 與尾端頓號(測解析)；
    # sid103 最新快照取代 sid102。未開設由 16 鄉鎮市扣除推得。
    "citycenter.tsv": (
        "id\tstatusheader_id\tunit_id\tlevel1_city\tlevel1_num"
        "\tlevel2_city\tlevel2_num\tlevel3_city\tlevel3_num\n"
        "1\t102\t1\t臺東市、成功鎮、\t２\t卑南鄉\t1\t\t0\n"
        "2\t102\t1\t\t\t\t\t\t\n"
        "3\t103\t1\t臺東市、成功鎮、關山鎮\t3\t卑南鄉\t1\t\t0\n"
    ),
    # floodview：地區淹水概況，整批快照。sid101 整列留白＋「無淹水災情」佔位(過濾)；
    # sid102 兩列(台東市淹水/長濱鄉)；sid103 無 floodview → snapshot carry-forward sid102。
    "floodview.tsv": (
        "id\tstatusheader_id\tunit_id\tarea\tover\trecovered\trecovering\tremark\n"
        "1\t101\t8\t\t\t\t\t無淹水災情\n"
        "2\t102\t8\t台東市\t1\t1\t0\t大學路底\n"
        "3\t102\t8\t長濱鄉\t2\t1\t1\t\n"
    ),
    # water：水利設施供水，整批快照。sid101 全 0「供水正常」佔位(過濾)；
    # sid102 東河鄉影響 556 戶；單位別由 unit 表(id5)解析。
    "water.tsv": (
        "id\tstatusheader_id\tunit_id\taffect\trepaired\tforrepaire\tremark\n"
        "1\t101\t5\t0\t0\t0\t截至通報時間為止，本處轄區供水正常\n"
        "2\t102\t5\t556\t556\t0\t東河鄉泰源系統地區停電影響供水約556戶，已復電\n"
    ),
    # electricity：維生管線電力累計彙總，整批快照·carry-forward。sid101 供電正常(全0,不過濾)；
    # sid102 曾停電4107戶；sid103 無 electricity → carry-forward sid102(測落後結構表沿用)。
    "electricity.tsv": (
        "id\tstatusheader_id\tunit_id\taffect\trepaired\tforrepaire\tremark\n"
        "1\t101\t8\t0\t0\t0\t本處轄區供電正常\n"
        "2\t102\t8\t4107\t3732\t375\t颱風期間曾停電4107戶、修復3732戶、搶修中375戶\n"
    ),
}


@pytest.fixture()
def export_dir(tmp_path: Path) -> Path:
    for name, content in _FILES.items():
        (tmp_path / name).write_text(content, encoding="utf-8")
    return tmp_path


@pytest.fixture()
def tables(export_dir: Path) -> dict:
    return be.load_tables(export_dir)


def test_load_tables_unescape(tables):
    det = {r["id"]: r for r in tables["eventdetail"]}
    assert det["3"]["content"] == "道路封閉<br />\n第二行"  # \\n → 真換行
    assert len(tables["eventdetail"]) == 5


def test_resolve_event_picks_max_id_on_match(tables):
    assert be.resolve_event(tables, "測試") == 27
    with pytest.raises(ValueError):
        be.resolve_event(tables, "不存在的颱風")


def test_report_cutoffs_sorted_and_numbered(tables):
    cuts = be.report_cutoffs(tables, 27)
    assert [c[0] for c in cuts] == [1, 2, 3]
    assert [c[1] for c in cuts] == [101, 102, 103]
    assert cuts[0][2] == "2024-09-29T22:07:07+08:00"


def test_report_cutoffs_title_parse_and_dedup():
    """報次號/時段取自標題、相鄰重複送單去重（鏡像山陀兒第十五報/第二十一報）。

    合成最小 statusheader（值虛構，結構鏡像看板）：第十五報重複送一筆（相差 5 秒）→ 去重；
    報次號取自標題中文數字（自我校正，不靠序位）；統計截止取標題排定時段（-HH時）。
    """
    rows = [
        {"id": "116", "title": "颱風處置報告(第十五報-21時)",
         "eventheader_id": "27", "indate": "2024-10-01 20:10:56"},
        {"id": "117", "title": "颱風處置報告(第十五報-21時)",   # 重複送單(+5s)
         "eventheader_id": "27", "indate": "2024-10-01 20:11:01"},
        {"id": "122", "title": "颱風處置報告(第二十報-12時)",
         "eventheader_id": "27", "indate": "2024-10-02 11:20:36"},
        {"id": "123", "title": "颱風處置報告(第二十一報-15時)",  # 標題 15時、indate 卻是 12:38
         "eventheader_id": "27", "indate": "2024-10-02 12:38:37"},
        {"id": "106", "title": "颱風處置報告(第六報-18時)\t",     # 標題尾巴帶 \t 仍須解析
         "eventheader_id": "27", "indate": "2024-09-30 16:31:51"},
    ]
    cuts = be.report_cutoffs({"statusheader": rows}, 27)
    by_seq = {c[0]: c for c in cuts}
    ids = [c[1] for c in cuts]

    assert 117 not in ids                       # 重複送單被去重
    assert by_seq[15][1] == 116                  # 報次號取自標題（非序位）
    assert by_seq[20][1] == 122
    assert by_seq[21][1] == 123
    # 統計截止用標題排定時段：第二十一報→15時（非 indate 的 12時），對齊人工第21報
    assert by_seq[21][2] == "2024-10-02T15:00:00+08:00"
    assert by_seq[15][2] == "2024-10-01T21:00:00+08:00"
    assert by_seq[6][2] == "2024-09-30T18:00:00+08:00"   # 尾巴 \t 不影響解析


def test_clean_content_strips_html():
    assert be.clean_content("道路封閉<br />\n第二行") == "道路封閉\n第二行"
    assert be.clean_content("<p>x</p>") == "x"
    assert be.clean_content(None) == ""


def test_build_evidence_dedup_and_cutoff(tables):
    # 第二報 cutoff = 2024-09-30 08:22:57：含 63/1(更新版) + 68/8；78/1 太晚、別事件排除
    ev = be.build_evidence(tables, 27, "2024-09-30T08:22:57+08:00")
    dis = [e["content"] for e in ev if e["source_type"] == "Fire_Dept_Scraper"]
    msgs = {d["category"]: d["content"] for d in dis}
    assert msgs["重要即時訊息"] == "更新版訊息"           # dedup 取最新
    assert "維生管線(電力)" not in msgs                   # 晚於 cutoff
    assert msgs["交通運輸(道路)"] == "道路封閉\n第二行"   # HTML 清理 + department 對應
    assert any(d["department"] == "建設處" for d in dis)


def test_build_evidence_keep_all(tables):
    ev = be.build_evidence(tables, 27, "2024-09-30T08:22:57+08:00", dedup_latest=False)
    msg_contents = [e["content"]["content"] for e in ev
                    if e["source_type"] == "Fire_Dept_Scraper"
                    and e["content"]["category"] == "重要即時訊息"]
    assert msg_contents == ["第一版訊息", "更新版訊息"]   # 保留逐筆


def test_build_evidence_weather_carry_forward(tables):
    # 第三報 cutoff：風在 sid103、雨最新在 sid102（carry-forward）
    ev = be.build_evidence(tables, 27, "2024-09-30T12:00:00+08:00")
    wind = [e["content"] for e in ev if "wind_speed" in e["content"]]
    rain = [e["content"] for e in ev if "rainfall_24hr" in e["content"]]
    assert len(wind) == 1 and wind[0]["township"] == "大武鄉"   # 取到 sid103 風
    assert len(rain) == 1 and rain[0]["township"] == "成功鎮"   # carry-forward sid102 雨
    assert rain[0]["rainfall_24hr"] == 130.5


def test_build_state_shape(tables):
    state = be.build_state(tables, "測試", 2)
    assert state["report_seq"] == 2
    assert state["d_state_vector"]["timestamp"] == "2024-09-30T08:22:57+08:00"
    assert state["compiled_time"] == state["d_state_vector"]["timestamp"]
    assert isinstance(state["raw_evidence"], list) and state["raw_evidence"]
    with pytest.raises(IndexError):
        be.build_state(tables, "測試", 99)


def test_build_equipment_dispatch_carry_forward_and_haixun(tables):
    hid = be.resolve_event(tables, "測試")
    rows = be.build_equipment_dispatch(tables, hid, "2024-09-30 12:00:00")
    by_town = {r["鄉鎮市"]: r for r in rows}
    # 臺東市 多報快照 → 逐鄉鎮 carry-forward 取較新 sid102(20/8)，而非 sid101(10/5)
    assert by_town["臺東市"]["警察人"] == 20
    assert by_town["臺東市"]["警察車"] == 8
    assert by_town["臺東市"]["國軍人"] == 1
    # 海巡存於 other 自由文字「海巡(3)人、海巡(2)車」→ 正則解析
    assert by_town["臺東市"]["海巡人"] == 3
    assert by_town["臺東市"]["海巡車"] == 2
    # 成功鎮獨立 statusheader 也納入
    assert by_town["成功鎮"]["警察人"] == 5
    # build_state 帶出 equipment_dispatch 鍵
    state = be.build_state(tables, "測試", 3)
    assert any(r["鄉鎮市"] == "臺東市" for r in state["equipment_dispatch"])
    # build_state 帶出 emergency_setup 鍵（citycenter → 肆.一）
    assert {r["類別"] for r in state["emergency_setup"]} == {
        "一級開設", "二級開設", "三級常設", "未開設"}


def test_build_river_levels_snapshot_and_placeholder(tables):
    hid = be.resolve_event(tables, "測試")
    # 第一報 cutoff（sid101 只有未達警戒佔位）→ 過濾後空清單
    assert be.build_river_levels(tables, hid, "2024-09-29 22:07:07") == []
    # 第二報 cutoff（sid102）→ 卑南溪 + 鹿野溪兩站，欄位對應
    rows = be.build_river_levels(tables, hid, "2024-09-30 08:22:57")
    by_river = {r["河川名稱"]: r for r in rows}
    assert set(by_river) == {"卑南溪", "鹿野溪"}
    assert by_river["卑南溪"]["水位站名稱"] == "台東大橋"
    assert by_river["卑南溪"]["警戒值"] == "27.9"
    assert by_river["卑南溪"]["最高水位"] == "28.3"
    # 第三報 cutoff（sid103 只列卑南溪）→ snapshot 不殘留已退出的鹿野溪
    later = be.build_river_levels(tables, hid, "2024-09-30 12:00:00")
    assert [r["河川名稱"] for r in later] == ["卑南溪"]
    assert later[0]["最高水位"] == "31.2"


def test_build_debris_flow_yellow_red_and_placeholder(tables):
    hid = be.resolve_event(tables, "測試")
    # 第一報 cutoff（黃/紅皆未發布佔位）→ 空清單
    assert be.build_debris_flow(tables, hid, "2024-09-29 22:07:07") == []
    # 第三報 cutoff：黃色最新在 sid102（延平鄉）、紅色最新在 sid103（卑南鄉）→ 合併
    rows = be.build_debris_flow(tables, hid, "2024-09-30 12:00:00")
    by_color = {r["警戒色"]: r for r in rows}
    assert by_color["黃色"]["鄉鎮市"] == "延平鄉"
    assert by_color["黃色"]["數量"] == "5"
    assert by_color["紅色"]["鄉鎮市"] == "卑南鄉"
    assert by_color["紅色"]["村里"] == "嘉豐村達紅色警戒"


def test_build_state_carries_river_and_debris_keys(tables):
    state = be.build_state(tables, "測試", 3)
    assert [r["河川名稱"] for r in state["river_levels"]] == ["卑南溪"]
    assert {r["警戒色"] for r in state["debris_flow"]} == {"黃色", "紅色"}


def test_build_evacuation_rows_carry_forward_not_wiped(tables):
    hid = be.resolve_event(tables, "測試")
    # 第一報 cutoff（sid101 佔位）→ 空
    assert be.build_evacuation_rows(tables, hid, "2024-09-29 22:07:07") == []
    # 第三報 cutoff：sid103 只更新臺東市 → 成功鎮(sid102)不可被洗掉；臺東市取最新累計10(非加總6)
    rows = be.build_evacuation_rows(tables, hid, "2024-09-30 12:00:00")
    by_town = {r["鄉鎮市"]: r for r in rows}
    assert set(by_town) == {"臺東市", "成功鎮"}              # 部分更新不洗掉其他鄉鎮
    assert by_town["臺東市"]["累計撤離"] == "10"             # carry-forward 取最新一筆
    assert by_town["臺東市"]["實際撤離"] == "8"
    assert by_town["成功鎮"]["累計撤離"] == "1"              # 沿用 sid102


def test_build_shelter_rows_mapping_and_latest(tables):
    hid = be.resolve_event(tables, "測試")
    rows = be.build_shelter_rows(tables, hid, "2024-09-30 12:00:00")
    assert len(rows) == 1
    r = rows[0]
    assert r["鄉鎮市"] == "臺東市" and r["收容場所"] == "測試收容所甲"
    assert r["收容合計"] == "3" and r["收容男"] == "2" and r["收容女"] == "1"  # 取 sid103 最新
    assert r["聯絡電話"] == "089-111111"


def test_build_state_carries_evac_shelter_keys(tables):
    state = be.build_state(tables, "測試", 3)
    assert {r["鄉鎮市"] for r in state["evacuation_rows"]} == {"臺東市", "成功鎮"}
    assert [r["收容場所"] for r in state["shelter_rows"]] == ["測試收容所甲"]


def test_build_casualty_rows_snapshot_and_empty_to_zero(tables):
    hid = be.resolve_event(tables, "測試")
    # 第一報 cutoff（sid101 佔位 country 空）→ 過濾後空清單
    assert be.build_casualty_rows(tables, hid, "2024-09-29 22:07:07") == []
    # 第三報 cutoff：snapshot 取最新 sid103（蘭嶼鄉 injured 更新為 20）
    rows = be.build_casualty_rows(tables, hid, "2024-09-30 12:00:00")
    by_town = {r["鄉鎮市別"]: r for r in rows}
    assert set(by_town) == {"蘭嶼鄉", "臺東市"}
    assert by_town["蘭嶼鄉"]["死亡"] == 0 and by_town["蘭嶼鄉"]["失蹤"] == 0  # 空字串→0
    assert by_town["蘭嶼鄉"]["受傷"] == 20                                  # 取 sid103 最新
    assert by_town["臺東市"]["死亡"] == 1 and by_town["臺東市"]["受傷"] == 4


def test_build_climbing_liaison_dedup_most_complete(tables):
    hid = be.resolve_event(tables, "測試")
    cl = be.build_climbing_liaison(tables, hid, "2024-09-30 12:00:00")
    # 同 sid 兩列(一完整一全空)→取最完整一筆，鍵對齊 composer _CLIMBING_PAIRS
    assert cl["未上山件次"] == 36 and cl["未上山人數"] == 137
    assert cl["已入山件次"] == 32 and cl["已下山人數"] == 182
    assert cl["尚未聯繫件次"] == 0


def test_build_fisher_relocation_zero_vs_nonzero(tables):
    hid = be.resolve_event(tables, "測試")
    # 第二報 cutoff（sid102 全零）→ ''（composer 顯示「無」）
    assert be.build_fisher_relocation(tables, hid, "2024-09-30 08:22:57") == ""
    # 第三報 cutoff（sid103 非零）→ 敘述字串含累計與統計時間
    s = be.build_fisher_relocation(tables, hid, "2024-09-30 12:00:00")
    assert "2船15人" in s and "113年10月2日18時" in s


def test_build_state_carries_casualty_mount_fisher_keys(tables):
    state = be.build_state(tables, "測試", 3)
    assert {r["鄉鎮市別"] for r in state["casualty_rows"]} == {"蘭嶼鄉", "臺東市"}
    assert state["climbing_liaison"]["未上山件次"] == 36
    assert "2船15人" in state["fisher_relocation"]


def test_build_emergency_setup_snapshot_levels_and_unset(tables):
    hid = be.resolve_event(tables, "測試")
    # 第一報 cutoff（無 citycenter 快照 ≤ 此時）→ 空清單（composer 退回 0 骨架）
    assert be.build_emergency_setup(tables, hid, "2024-09-29 22:07:07") == []
    # 第二報 cutoff（sid102 兩列）→ 取已開設最多一筆；尾端頓號清掉、成立數取解析長度
    mid = be.build_emergency_setup(tables, hid, "2024-09-30 08:22:57")
    by_cat = {r["類別"]: r for r in mid}
    assert by_cat["一級開設"]["成立數"] == "2"
    assert by_cat["一級開設"]["鄉鎮市名稱"] == "臺東市、成功鎮"   # 尾端頓號清掉
    # 第三報 cutoff（sid103 最新快照取代 sid102）
    rows = be.build_emergency_setup(tables, hid, "2024-09-30 12:00:00")
    assert [r["類別"] for r in rows] == ["一級開設", "二級開設", "三級常設", "未開設"]
    by_cat = {r["類別"]: r for r in rows}
    assert by_cat["一級開設"]["成立數"] == "3"
    assert by_cat["一級開設"]["鄉鎮市名稱"] == "臺東市、成功鎮、關山鎮"
    assert by_cat["二級開設"]["成立數"] == "1" and by_cat["二級開設"]["鄉鎮市名稱"] == "卑南鄉"
    assert by_cat["三級常設"]["成立數"] == "0" and by_cat["三級常設"]["鄉鎮市名稱"] == ""
    # 未開設 = 16 - 4 = 12，且不含已開設者
    assert by_cat["未開設"]["成立數"] == "12"
    assert "臺東市" not in by_cat["未開設"]["鄉鎮市名稱"]
    assert "大武鄉" in by_cat["未開設"]["鄉鎮市名稱"]


def test_build_floodview_rows_snapshot_and_placeholder(tables):
    hid = be.resolve_event(tables, "測試")
    # 第一報 cutoff（sid101 整列留白「無淹水災情」佔位）→ 過濾後空清單
    assert be.build_floodview_rows(tables, hid, "2024-09-29 22:07:07") == []
    # 第二報 cutoff（sid102）→ 台東市 + 長濱鄉兩列，DB 原生欄位對應
    rows = be.build_floodview_rows(tables, hid, "2024-09-30 08:22:57")
    by_area = {r["區域"]: r for r in rows}
    assert set(by_area) == {"台東市", "長濱鄉"}
    assert by_area["台東市"]["淹水"] == "1" and by_area["台東市"]["備註"] == "大學路底"
    assert by_area["長濱鄉"]["退水中"] == "1"
    # 第三報 cutoff（sid103 無 floodview）→ snapshot carry-forward sid102，不殘空
    later = be.build_floodview_rows(tables, hid, "2024-09-30 12:00:00")
    assert {r["區域"] for r in later} == {"台東市", "長濱鄉"}


def test_build_water_rows_snapshot_and_placeholder(tables):
    hid = be.resolve_event(tables, "測試")
    # 第一報 cutoff（sid101 全 0「供水正常」佔位）→ 過濾後空清單
    assert be.build_water_rows(tables, hid, "2024-09-29 22:07:07") == []
    # 第二報 cutoff（sid102）→ 影響 556 戶一列；單位別由 unit 表(id5)解析
    rows = be.build_water_rows(tables, hid, "2024-09-30 08:22:57")
    assert len(rows) == 1
    assert rows[0]["影響戶數"] == "556" and rows[0]["已修復"] == "556"
    assert "自來水" in rows[0]["單位別"]
    assert "東河鄉" in rows[0]["說明"]


def test_build_state_carries_flooding_water_keys(tables):
    state = be.build_state(tables, "測試", 3)
    assert {r["區域"] for r in state["flooding"]} == {"台東市", "長濱鄉"}
    # 第三報 water snapshot carry-forward sid102
    assert state["water_facility"][0]["影響戶數"] == "556"


def test_build_electricity_snapshot_carry_forward(tables):
    hid = be.resolve_event(tables, "測試")
    # 第一報 cutoff（sid101 供電正常）→ 全 0 但不過濾（電力恆顯示累計狀態）
    e1 = be.build_electricity(tables, hid, "2024-09-29 22:07:07")
    assert e1["影響數目"] == "0" and e1["備註"] == "本處轄區供電正常"
    # 第二報 cutoff（sid102）→ 曾停電 4107 戶；單位別由 unit 表解析
    e2 = be.build_electricity(tables, hid, "2024-09-30 08:22:57")
    assert e2["影響數目"] == "4107" and e2["搶修完成"] == "3732" and e2["尚待修復"] == "375"
    assert "4107" in e2["備註"]
    # 第三報 cutoff（sid103 無 electricity）→ carry-forward 沿用 sid102（落後結構表仍接）
    e3 = be.build_electricity(tables, hid, "2024-09-30 12:00:00")
    assert e3["影響數目"] == "4107"
    # build_state 帶出 electricity 鍵
    state = be.build_state(tables, "測試", 3)
    assert state["electricity"]["影響數目"] == "4107"


def test_require_columns_raises_on_schema_drift(tables):
    # 模擬看板改 schema：移除 evacuation 的 country 欄 → 應大聲報錯而非無聲產空
    tables["evacuation"] = [{"statusheader_id": "102", "village": "x"}]
    with pytest.raises(KeyError):
        be.build_evacuation_rows(tables, 27, "2024-09-30 12:00:00")


# ── 6-G：交通災情（陸.三）＋壹章一行式摘要 ───────────────────────────


def test_build_traffic_incidents_road_dedup_latest(tables):
    hid = be.resolve_event(tables, "測試")
    # 第二報 cutoff：交通運輸(道路) 僅 sid?/建設處一筆（type 68, unit 8）→ 一列道路明細
    rows = be.build_traffic_incidents(tables, hid, "2024-09-30 08:22:57")
    assert len(rows) == 1
    assert rows[0]["類別"] == "道路"
    assert rows[0]["來源單位"] == "建設處"
    assert "道路封閉" in rows[0]["內容"]
    # build_state 帶出 traffic_incidents 鍵
    state = be.build_state(tables, "測試", 2)
    assert state["traffic_incidents"] and state["traffic_incidents"][0]["類別"] == "道路"


# 觀光處交通資訊全文（鏡像格式：頂層「[一二]、運輸別」，鐵路段內含巢狀標號）
_TRANSIT_TEXT = (
    "交通資訊：\n"
    "一、鐵路：\n一、 西部幹線：對號列車全部停駛。\n三、 南迴線：全線停駛。\n"
    "二、船舶：\n1.臺東-綠島全部停駛\n2.臺東-蘭嶼全部停駛\n"
    "三、航空：\n1.立榮航空全數取消\n"
    "四、客運：\n1.東台灣客運全面停駛\n"
    "五、公路：開放通行"
)


def _traffic_tables():
    """最小 tables：含交通運輸(道路) + (鐵路…) eventdetail，測 build_traffic_summary。"""
    return {
        "eventtype": [
            {"id": "68", "type": "交通運輸(道路)"},
            {"id": "71", "type": "交通運輸(鐵路、公車、船班、航空)"},
        ],
        "unit": [{"id": "8", "unit": "建設處"}, {"id": "33", "unit": "觀光發展處"}],
        "statusheader": [{"id": "201", "eventheader_id": "27", "indate": "2024-10-02 10:00:00"}],
        "eventdetail": [
            {"id": "a", "header_id": "27", "type_id": "68", "unit_id": "8",
             "content": "197縣道25~36K道路封閉中。", "addtime": "2024-10-02 09:00:00"},
            {"id": "b", "header_id": "27", "type_id": "71", "unit_id": "33",
             "content": _TRANSIT_TEXT, "addtime": "2024-10-02 09:30:00"},
        ],
    }


def test_extract_transit_segment_anchors_on_mode_not_numeral():
    # 鐵路段內有巢狀「一、 西部幹線」「三、 南迴線」→ 不可被當頂層切走；去列首流水號
    seg = be._extract_transit_segment(_TRANSIT_TEXT, "鐵路")
    assert "全線停駛" in seg and "對號列車全部停駛" in seg
    assert "船舶" not in seg                       # 不跨段
    assert "。、" not in seg                        # 句尾句號已去、頓號串接乾淨
    assert be._extract_transit_segment(_TRANSIT_TEXT, "船舶") == "臺東-綠島全部停駛、臺東-蘭嶼全部停駛"
    assert be._extract_transit_segment(_TRANSIT_TEXT, "客運") == "東台灣客運全面停駛"
    assert be._extract_transit_segment(_TRANSIT_TEXT, "高鐵") == ""   # 找不到該段


def test_build_traffic_summary_road_count_and_transit_modes():
    t = _traffic_tables()
    s = be.build_traffic_summary(t, 27, "2024-10-02 15:00:00")
    assert "道路：已取得各單位道路災情通報" in s
    assert "計 1 處" not in s
    assert "建設處" in s and "詳見陸、三" in s
    assert "鐵路：" in s and "船舶：臺東-綠島全部停駛" in s
    assert "航空：立榮航空全數取消" in s and "客運：東台灣客運全面停駛" in s
    # 縮排（全形空白）逐行
    assert all(ln.startswith("　　") for ln in s.split("\n"))


def test_build_traffic_summary_empty_when_no_traffic():
    empty = {"eventtype": [{"id": "68", "type": "交通運輸(道路)"}], "unit": [],
             "statusheader": [], "eventdetail": []}
    assert be.build_traffic_summary(empty, 27, "2024-10-02 15:00:00") == ""


@pytest.mark.parametrize("content", [
    "尚待業者確認", "目前正常營運", "甲線正常，乙線待確認",
    "尚未恢復正常", "81班待確認", "7.3級地震後待確認",
])
def test_transit_preserves_status_without_keyword_inference(content):
    assert be._extract_transit_segment("一、航空：\n" + content, "航空") == content


def test_transit_empty_and_long_exception_are_not_normal():
    assert be._extract_transit_segment("一、航空：\n二、客運：正常營運", "航空") == "未提供運行情況，待確認"
    long_notice = "甲線依公告時刻營運，" * 12
    result = be._extract_transit_segment("一、鐵路：\n" + long_notice + "\n乙線仍待確認", "鐵路")
    assert "乙線仍待確認" in result
    assert long_notice in result


def test_build_summary_power_from_electricity():
    s = be.build_summary_power(
        {"影響數目": "8075", "搶修完成": "8075", "尚待修復": "0"}, [])
    assert "曾停電 8075 戶" in s and "修復 8075 戶" in s and "仍停電 0 戶" in s
    assert "民生用水：未提供，待確認" in s
    assert "電信：未提供，待確認" in s
    # 有 water 列 → 帶影響戶數
    s2 = be.build_summary_power(
        {"影響數目": "1", "搶修完成": "0", "尚待修復": "1"},
        [{"單位別": "自來水第十區", "影響戶數": "556"}])
    assert "556 戶" in s2
    assert "電力：未提供，待確認" in be.build_summary_power({}, [])


def test_summary_telecom_preserves_faults_even_without_electricity():
    source = "全縣故障基地台：286座、目前已修復：205座、目前仍故障：81座。"
    for electricity in ({}, {"影響數目": "182", "搶修完成": "182", "尚待修復": "0"}):
        summary = be.build_summary_power(
            electricity, [], telecom_freetext=source, telecom_unit="中華電信")
        assert "中華電信：" + source in summary
        assert "正常" not in summary


def test_build_state_telecom_summary_uses_event_and_cutoff(tables):
    from backend.services.report_composer import compose_markdown_with_values
    from backend.services.value_provenance import run_value_source_check

    tables["eventtype"].append({"id": "999", "type": "維生管線(通訊)"})
    source = "全縣故障基地台：286座、目前已修復：205座、目前仍故障：81座。"
    for row_id, header, time, content in (
        ("901", "27", "2024-09-30 08:00:00", source),
        ("902", "27", "2024-10-05 00:00:00", "已全部修復"),
        ("903", "9", "2024-09-30 08:01:00", "通訊正常"),
    ):
        tables["eventdetail"].append({"id": row_id, "header_id": header,
            "type_id": "999", "unit_id": "1", "content": content, "addtime": time})
    state = be.build_state(tables, "測試", 2, header_id=27)
    assert source in state["summary_power"]
    assert "已全部修復" not in state["summary_power"]
    assert "通訊正常" not in state["summary_power"]
    body, trace = compose_markdown_with_values(state)
    line = next(i for i, text in enumerate(body.splitlines(), 1) if "(三)電信：" in text)
    checked = run_value_source_check({**state, "draft_report": {"body": body}, "value_trace": trace})
    telecom_values = [r for r in checked["records"] if r["line_no"] == line and r["value"] in (286, 205, 81)]
    assert len(telecom_values) == 3
    assert all(r["status"] == "sourced" for r in telecom_values)
    state["raw_evidence"] = [e for e in state["raw_evidence"]
                             if e.get("content", {}).get("category") != "維生管線(通訊)"]
    body, trace = compose_markdown_with_values(state)
    checked = run_value_source_check({**state, "draft_report": {"body": body}, "value_trace": trace})
    telecom_values = [r for r in checked["records"] if r["line_no"] == line and r["value"] in (286, 205, 81)]
    assert len(telecom_values) == 3
    assert all(r["status"] == "unsourced" for r in telecom_values)


def test_build_summary_casualty_sums():
    assert be.build_summary_casualty([{"死亡": 0, "失蹤": 0, "受傷": 24}]) == "受傷 24 人"
    assert be.build_summary_casualty(
        [{"死亡": 2, "失蹤": 1, "受傷": 3}]) == "死亡 2 人、失蹤 1 人、受傷 3 人"
    assert be.build_summary_casualty([{"死亡": 0, "失蹤": 0, "受傷": 0}]) == ""   # 全 0 → 空
    assert be.build_summary_casualty([]) == ""


def test_build_summary_river_warning_count():
    two = [
        {"河川名稱": "卑南溪", "水位站名稱": "台東大橋", "警戒值": "27.9", "最高水位": "29.1"},
        {"河川名稱": "卑南溪", "水位站名稱": "瑞源", "警戒值": "162.4", "最高水位": "162.6"},
    ]
    assert be.build_summary_river(two) == "卑南溪台東大橋等 2 站達警戒水位（詳見參、三）"
    one = [{"河川名稱": "卑南溪", "水位站名稱": "台東大橋", "警戒值": "27.9", "最高水位": "29.1"}]
    assert be.build_summary_river(one) == "卑南溪台東大橋達警戒水位（詳見參、三）"
    below = [{"河川名稱": "卑南溪", "水位站名稱": "鸞山大橋", "警戒值": "112.8", "最高水位": "111.9"}]
    assert be.build_summary_river(below) == "已提供測站均未達警戒水位"
    assert be.build_summary_river([]) == "未提供河川水位資料，待確認"


def test_build_summary_shelter_sums():
    s = be.build_summary_shelter(
        [{"預計撤離": "10", "累計撤離": "8"}, {"預計撤離": "5", "累計撤離": "5"}],
        [{"收容合計": "3", "收容男": "2", "收容女": "1"}])
    assert s == "應撤離 15 人、已撤離 13 人；開設 1 處收容所、收容 3 人（2 男 1 女）"
    assert be.build_summary_shelter([], []) == ""


# ── 雙軌取數策略（結構表 vs 自由文字彙總，不一致→並陳待人工確認）─────────

def test_build_summary_shelter_dual_source_when_mismatch():
    # 結構表累計撤離 969（漏建列）vs 自由文字「全縣撤離共2,763位」→ 兩數並陳待人工確認
    evac = [{"預計撤離": "1000", "累計撤離": "969"}]
    ft = "民政處：截至12:00全縣撤離共2,763位（詳逐鄉鎮明細）"
    s = be.build_summary_shelter(evac, [], evac_freetext=ft, evac_unit="民政處")
    assert "結構表 969 人" in s
    assert "2,763" in s and "民政處" in s
    assert "資料來源落差，待人工確認" in s
    # 一致（自由文字也 969）→ 不並陳，走結構表
    s2 = be.build_summary_shelter(
        evac, [], evac_freetext="撤離共969人", evac_unit="民政處")
    assert "待人工確認" not in s2 and "已撤離 969 人" in s2


def test_build_summary_power_dual_source_when_mismatch():
    elec = {"影響數目": "8075", "搶修完成": "8075", "尚待修復": "0"}
    # 結構表仍停電 0（過時）vs 台電自由文字「仍停電320戶」搶修中 → 並陳待人工確認
    s = be.build_summary_power(
        elec, [], power_freetext="台電13:54通報，仍停電320戶搶修中", power_unit="台電")
    assert "待人工確認" in s and "320" in s and "台電" in s
    # 一致（自由文字仍停電 0 戶）→ 走結構表
    s2 = be.build_summary_power(
        elec, [], power_freetext="仍停電0戶，已恢復正常", power_unit="台電")
    assert "待人工確認" not in s2 and "仍停電 0 戶" in s2


def test_build_opening_narrative_power_dual_source():
    # 壹開頭概述段：結構表仍停電 0 vs 台電自由文字 320 → 並陳待人工確認（與壹.二同口徑）
    state = {
        "electricity": {"影響數目": "8075", "尚待修復": "0"},
        "power_ft": "颱風期間台東全縣曾停電9993戶、修復9673戶、目前仍停電320戶",
        "power_unit": "台電",
    }
    s = be.build_opening_narrative(state)
    assert "320" in s and "結構表仍停電 0 戶" in s and "待人工確認" in s
    assert "現已全數復電" not in s
    # 一致（自由文字仍停電 0）→ 回到結構表敘述
    state["power_ft"] = "仍停電0戶，已恢復正常"
    s2 = be.build_opening_narrative(state)
    assert "現已全數復電" in s2 and "待人工確認" not in s2


def test_build_summary_casualty_dual_source_when_mismatch():
    rows = [{"死亡": 0, "失蹤": 0, "受傷": 19}]
    s = be.build_summary_casualty(rows, casualty_freetext="全縣統計受傷28人")
    assert "結構表 受傷 19 人" in s and "28" in s and "待人工確認" in s
    # 一致 → 走結構表（無並陳）
    assert "待人工確認" not in be.build_summary_casualty(
        rows, casualty_freetext="受傷19人")


# ── 衝突標示旗標（E008 source_conflict：雙值+建議+理由+人工確認，正文不變）──────

def test_dual_source_conflict_object_collected_for_evacuation():
    """撤離為高敏感主題：旗標帶雙值、建議 freetext、requires_human_review=True。"""
    evac = [{"預計撤離": "1000", "累計撤離": "969"}]
    conflicts: list = []
    s = be.build_summary_shelter(
        evac, [], evac_freetext="民政處：截至12:00全縣撤離共2,763位",
        evac_unit="民政處", conflicts=conflicts)
    assert "資料來源落差，待人工確認" in s        # 正文與舊版一字不變
    assert len(conflicts) == 1
    c = conflicts[0]
    assert c["topic"] == "evacuation" and c["label"] == "撤離"
    assert c["structured_value"] == 969 and c["freetext_value"] == 2763
    assert c["freetext_unit"] == "民政處" and "2,763" in c["freetext_excerpt"]
    assert c["system_suggestion"] == "freetext" and c["reason"]
    assert c["requires_human_review"] is True and c["severity"] == "P2"


def test_power_conflict_suggests_structured_and_not_high_sensitivity():
    """電力非高敏感：建議 structured（2026-06-21 拍板）、requires_human_review=False。"""
    elec = {"影響數目": "8075", "搶修完成": "8075", "尚待修復": "0"}
    conflicts: list = []
    be.build_summary_power(
        elec, [], power_freetext="台電13:54通報，仍停電320戶搶修中",
        power_unit="台電", conflicts=conflicts)
    c = conflicts[0]
    assert c["topic"] == "power"
    assert c["structured_value"] == 0 and c["freetext_value"] == 320
    assert c["system_suggestion"] == "structured"
    assert c["requires_human_review"] is False


def test_casualty_conflict_collected_with_unit():
    rows = [{"死亡": 0, "失蹤": 0, "受傷": 19}]
    conflicts: list = []
    be.build_summary_casualty(
        rows, casualty_freetext="全縣統計受傷28人",
        casualty_unit="消防局", conflicts=conflicts)
    c = conflicts[0]
    assert c["topic"] == "casualty" and c["structured_value"] == 19
    assert c["freetext_value"] == 28 and c["freetext_unit"] == "消防局"
    assert c["requires_human_review"] is True


def test_no_conflict_when_sources_consistent():
    evac = [{"預計撤離": "1000", "累計撤離": "969"}]
    conflicts: list = []
    be.build_summary_shelter(
        evac, [], evac_freetext="撤離共969人", evac_unit="民政處", conflicts=conflicts)
    assert conflicts == []


def test_build_state_exposes_source_conflicts_key(tables):
    state = be.build_state(tables, "測試", 2)
    assert isinstance(state["source_conflicts"], list)


def test_build_state_carries_traffic_and_summary_keys(tables):
    state = be.build_state(tables, "測試", 2)
    # 交通明細（道路）+ 交通摘要（道路處數）
    assert state["traffic_incidents"][0]["類別"] == "道路"
    assert "道路：已取得各單位道路災情通報" in state["traffic_summary"]
    # 壹章摘要欄（電力 4107 結構列 / 河川 / 收容）— 第二報 cutoff
    assert "曾停電 4107 戶" in state["summary_power"]
    assert "站達警戒水位" in state["summary_river"] or state["summary_river"] in ("已提供測站均未達警戒水位", "未提供河川水位資料，待確認")
    assert state["summary_shelter"]                    # 第二報已有撤離/收容
    # warning_zone 已設（合成 fixture 無警戒文字 → "" → composer 印「無」）
    assert state["warning_zone"] == ""


def test_build_warning_zone_from_important_message():
    tables = {
        "eventtype": [{"id": "63", "type": "重要即時訊息"}],
        "eventdetail": [
            {"header_id": "9", "type_id": "63", "addtime": "2024-10-01 10:00:00",
             "content": "本縣明日停止上班、停止上課"},
            {"header_id": "9", "type_id": "63", "addtime": "2024-10-03 08:43:00",
             "content": ("1、應變中心一級開設。<br />2、因應颱風，特劃定本縣"
                         "「向陽山區至大武山區」為限制或禁止人民進入之範圍。")},
        ],
    }
    # 報次早於警戒輸入（10/03）→ 無（如實 as-of-cutoff）
    assert be.build_warning_zone(tables, 9, "2024-10-02 15:00:00") == ""
    # 報次晚於警戒輸入 → 抽出警戒段、去項次號、不含中心開設
    wz = be.build_warning_zone(tables, 9, "2024-10-03 12:00:00")
    assert wz.startswith("因應颱風") and "限制或禁止人民進入" in wz
    assert "一級開設" not in wz


# ── MySQL 直讀（load_tables_from_db；假 pymysql，無真連線）──────────


def _db_url(*, user="db_reader", auth=None, host="10.0.0.9", port=13306, db="dspost", scheme="mysql"):
    """測試用連線字串：帳密在執行期才組出來，原始碼不留任何寫死的連線密碼。"""
    auth = secrets.token_hex(4) if auth is None else auth
    netloc = f"{user}:{auth}@{host}" + (f":{port}" if port else "")
    return "://".join([scheme, netloc]) + f"/{db}"


def test_parse_db_url_full_and_percent_encoded():
    raw = "p@" + secrets.token_hex(3)          # 含 @ 的帳密必須 URL 編碼後才能放進連線字串
    cfg = be._parse_db_url(_db_url(auth=quote(raw, safe="")))
    assert cfg == {"host": "10.0.0.9", "port": 13306, "user": "db_reader",
                   "password": raw, "database": "dspost"}


def test_parse_db_url_defaults_and_empty_password():
    cfg = be._parse_db_url(_db_url(user="root", auth="", host="127.0.0.1", port=None))
    assert cfg["port"] == 3306 and not cfg["password"]


def test_parse_db_url_rejects_bad_scheme_or_missing_db():
    with pytest.raises(ValueError):
        be._parse_db_url(_db_url(scheme="postgres", host="h", port=5432, db="db"))
    with pytest.raises(ValueError):
        be._parse_db_url(_db_url(host="h", port=3306, db=""))


def test_db_value_to_text_mirrors_tsv_typing():
    """直讀轉字串須與 TSV 載入同構：datetime 還原原格式、NULL→None、數字→str。"""
    from datetime import date
    from datetime import datetime as dt
    from decimal import Decimal

    assert be._db_value_to_text(None) is None
    assert be._db_value_to_text("文字") == "文字"
    assert be._db_value_to_text(27) == "27"
    assert be._db_value_to_text(Decimal("130.5")) == "130.5"
    assert be._db_value_to_text(dt(2024, 9, 29, 22, 7, 7)) == "2024-09-29 22:07:07"
    assert be._db_value_to_text(date(2024, 9, 29)) == "2024-09-29"
    assert be._db_value_to_text("位元組".encode("utf-8")) == "位元組"


def test_load_tables_from_db_requires_url(monkeypatch):
    monkeypatch.delenv("EOC_BOARD_DB_URL", raising=False)
    with pytest.raises(ValueError):
        be.load_tables_from_db()


def test_load_tables_from_db_stub_full_roundtrip(monkeypatch):
    """假 pymysql 驗證：全 _TABLES 逐表 SELECT、原生型別轉 str|None、連線必關閉。"""
    import sys
    import types
    from datetime import datetime as dt

    captured: dict = {}
    executed: list[str] = []
    closed: list[bool] = []

    class _Cursor:
        description = None

        def execute(self, sql):
            assert sql.startswith("SELECT * FROM `") and sql.endswith("`")
            executed.append(sql)
            self.description = (("id",), ("addtime",), ("note",))

        def fetchall(self):
            return [(27, dt(2024, 9, 29, 22, 7, 7), None)]

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    class _Conn:
        def cursor(self):
            return _Cursor()

        def close(self):
            closed.append(True)

    fake = types.ModuleType("pymysql")

    def _connect(**kwargs):
        captured.update(kwargs)
        return _Conn()

    fake.connect = _connect
    monkeypatch.setitem(sys.modules, "pymysql", fake)

    out = be.load_tables_from_db(_db_url())

    assert set(out) == set(be._TABLES)
    assert len(executed) == len(be._TABLES)
    assert out["eventheader"][0] == {"id": "27", "addtime": "2024-09-29 22:07:07", "note": None}
    assert captured["host"] == "10.0.0.9" and captured["port"] == 13306
    assert captured["database"] == "dspost" and captured["charset"] == "utf8mb4"
    assert closed == [True]


def test_load_tables_from_db_reads_env(monkeypatch):
    """未給參數時取 EOC_BOARD_DB_URL（.env 慣例，同 CWA_API_KEY 模式）。"""
    import sys
    import types

    class _Cursor:
        description = (("id",),)

        def execute(self, sql):
            pass

        def fetchall(self):
            return []

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    class _Conn:
        def cursor(self):
            return _Cursor()

        def close(self):
            pass

    fake = types.ModuleType("pymysql")
    fake.connect = lambda **kw: _Conn()
    monkeypatch.setitem(sys.modules, "pymysql", fake)
    monkeypatch.setenv("EOC_BOARD_DB_URL", _db_url())

    out = be.load_tables_from_db()
    assert set(out) == set(be._TABLES)


# ── load_tables_with_fallback（主 DB ↔ 備 TSV 切換）─────────────


def test_fallback_switches_to_tsv_on_db_error(export_dir, monkeypatch):
    """DB 連線類失敗 → 自動退 TSV，meta 記錄切換原因（供 stderr 警語與落帳）。"""
    def _boom(db_url=None):
        raise RuntimeError("Can't connect to MySQL server (timed out)")

    monkeypatch.setattr(be, "load_tables_from_db", _boom)
    tables, meta = be.load_tables_with_fallback(_db_url(user="u"), export_dir)
    assert set(tables) == set(be._TABLES)          # 內容來自 TSV 備援
    assert meta["source_used"] == "tsv"
    assert meta["fallback_reason"].startswith("[INTERNAL_ERROR]")
    assert "timed out" not in meta["fallback_reason"]


def test_fallback_does_not_mask_missing_url(monkeypatch, tmp_path):
    """缺 URL 是設定錯誤不是 failover：ValueError 照 raise，不切備援。"""
    monkeypatch.delenv("EOC_BOARD_DB_URL", raising=False)
    with pytest.raises(ValueError):
        be.load_tables_with_fallback(None, tmp_path)


def test_fallback_prefers_db_when_healthy(export_dir, monkeypatch):
    """主路徑健康 → 直接用 DB 結果，不碰 TSV（每 run 先試主路徑、不黏滯）。"""
    sentinel = {name: [] for name in be._TABLES}
    monkeypatch.setattr(be, "load_tables_from_db", lambda db_url=None: sentinel)
    tables, meta = be.load_tables_with_fallback(_db_url(user="u"), export_dir)
    assert tables is sentinel
    assert meta == {"source_used": "db", "fallback_reason": None}


# ── 正式資料 pipeline 補齊用 helpers（latest_event_seq / 純函式開設判斷 / header_id）──

_TZ8 = timezone(timedelta(hours=8))


def test_latest_event_seq_picks_latest_event_and_max_seq(tables):
    # eventheader 27(2024) 比 9(2019) 新 → 取 27；cutoffs 1~3 → 最大報次 3
    assert be.latest_event_seq(tables) == ("測試颱風災害應變中心", 3, 27)


def test_latest_event_seq_none_when_no_event_or_report(tables):
    assert be.latest_event_seq({"eventheader": []}) is None
    assert be.latest_event_seq(
        {"eventheader": tables["eventheader"], "statusheader": []}
    ) is None


def test_eoc_open_status_from_tables_pure_open_and_stale(tables):
    # 最新報次 indate=2024-09-30 12:00；1 小時內 → 開設(一級)；>6 小時 → closed
    open_status = be.eoc_open_status_from_tables(
        tables, now=datetime(2024, 9, 30, 13, 0, tzinfo=_TZ8))
    assert open_status.is_open is True
    assert open_status.event_id == 27
    assert open_status.top_level == "一級"

    stale = be.eoc_open_status_from_tables(
        tables, now=datetime(2024, 10, 1, 12, 0, tzinfo=_TZ8))
    assert stale.is_open is False
    assert stale.event_id == 27


def test_build_state_header_id_bypasses_resolve(tables):
    """header_id 給定時跳過 resolve_event 字串比對，內容與名稱解析版一致。"""
    via_name = be.build_state(tables, "測試", 2)
    via_id = be.build_state(tables, "亂給的名稱", 2, header_id=27)
    assert via_id["report_seq"] == 2
    for key in ("raw_evidence", "equipment_dispatch", "emergency_setup",
                "river_levels", "evacuation_rows"):
        assert via_id[key] == via_name[key]


def test_equipment_registry_uses_fixed_report_row_and_actual_header(tables):
    from backend.services.report_composer import compose_markdown_with_values

    state = be.build_state(tables, "測試", 2, header_id=27)
    registry = state["_value_source_registry"]

    taitung = registry["equipment_dispatch|0|警察(人)"]
    success = registry["equipment_dispatch|1|警察(車)"]
    assert taitung["source_record_id"] == "rescue#2"
    assert taitung["source_field"] == "rescue.police1_p"
    assert success["source_record_id"] == "rescue#3"
    assert success["source_field"] == "rescue.police1_c"
    assert "equipment_dispatch|2|消防(人)" not in registry

    _, records = compose_markdown_with_values(state)
    police = next(
        record for record in records
        if record.get("table_id") == "equipment_dispatch"
        and record.get("row_label") == "臺東市"
        and record.get("column") == "警察(人)"
    )
    coast = next(
        record for record in records
        if record.get("table_id") == "equipment_dispatch"
        and record.get("row_label") == "臺東市"
        and record.get("column") == "海巡(人)"
    )
    assert police["source"]["source_record_id"] == "rescue#2"
    assert coast["derived"] is True and "rescue.other" in coast["derivation"]
    # Partial source rows cannot produce a complete county total or fake zero cells.
    for table, row, column in (
        ("equipment_dispatch", "合計", "警察(人)"),
        ("equipment_dispatch", "關山鎮", "消防(人)"),
        ("lifeline_rows", "自來水", "影響數目"),
    ):
        assert not any(r.get("table_id") == table and r.get("row_label") == row
                       and r.get("column") == column for r in records)


def test_traffic_html_cleanup_preserves_exact_source_identity():
    tables = _traffic_tables()
    tables["eventdetail"][0]["content"] = "<p>197縣道25~36K道路封閉中。</p>"
    rows = be.build_traffic_incidents(tables, 27, "2024-10-02 15:00:00")
    assert "<p>" not in rows[0]["內容"]
    registry = be.build_value_source_registry(
        tables, {"traffic_incidents": rows}, 27, "2024-10-02T15:00:00")
    assert registry["traffic_incidents|0|內容"]["source_record_id"] == "eventdetail#a"
    assert registry["traffic_incidents|0|內容"]["source_field"] == "eventdetail.content"
    # Without an identity, equal text is not sufficient evidence.
    rows[0].pop("_source_record_id")
    registry = be.build_value_source_registry(
        tables, {"traffic_incidents": rows}, 27, "2024-10-02T15:00:00")
    assert "traffic_incidents|0|內容" not in registry


def test_current_data_cutoff_includes_newer_entries_preserving_formal_history(tables):
    old = be.build_state(tables, '測試', 1, compare_sources=False)
    current = be.build_state(tables, '測試', 1, compare_sources=False,
                             data_cutoff=datetime.fromisoformat('2024-09-30T12:30:00+08:00'))
    assert old['compiled_time'] == current['board_report_cutoff']
    assert current['compiled_time'] == '2024-09-30T12:30:00+08:00'
    assert old['report_seq'] == current['report_seq'] == 1
    assert old['river_levels'] == [] and current['river_levels'][0]['最高水位'] == '31.2'
    assert '更新版訊息' in str(current['raw_evidence'])
    assert '更新版訊息' not in str(old['raw_evidence'])
    assert '別場事件' not in str(current['raw_evidence'])
    assert be.build_state(tables, '測試', 1, compare_sources=False) == old
