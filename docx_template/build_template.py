# -*- coding: utf-8 -*-
"""
build_template.py — 由「山陀兒颱風處置報告(第二十一報)」逆向工程而來的
                    樣式 (Styles) 驅動 docx 範本產生器。

來源檔逆向結果（read-only 分析）：
  版面   : A4 直向 11906x16838 twips；邊界 上/下1247 左/右1134，header851/footer992；無頁首頁尾
  字體   : CJK = 標楷體 (DFKai-SB)；Latin doc-default = Times New Roman
  主標題 : 標楷體 16pt(sz32) 粗、置中、line320 atLeast
  副標   : 標楷體 12pt(sz24) 靠右（統計截止時間）
  第一層 : 標楷體 16pt 粗、左右對齊、ind left900 hanging720（原 壹、貳…）
  第二層 : 標楷體 14pt(sz28) 粗、左右對齊、ind left1202 hanging1202（原 一、二…）
  內文   : 標楷體 14pt、ind left850

原檔的「壹、/一、」序號其實是手打文字、非多層次清單。本程式一次產出兩個版本：
  範本A_自動編號.docx      : 多層次清單綁進 Heading 樣式，序號由 Word 自動產生；本文段落只掛 pStyle
  範本B_序號placeholder.docx: 樣式只定義外觀，序號當可替換 Placeholder 文字

所有外觀皆寫進 styles.xml，本文 (document.xml) 段落僅 <w:pStyle>，無任何手動 rPr/pPr。
"""
import os
import zipfile

OUT_DIR = os.path.dirname(os.path.abspath(__file__))

W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
KAI = "標楷體"  # DFKai-SB

XML_DECL = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
# 2026-10-23：正文與各層內文清單固定 25pt；不受 18pt 文件格線取整影響。
# 不改 Normal，避免把新行距連帶套到標題、表格或其他繼承樣式。
BODY_SPACING = '<w:snapToGrid w:val="0"/><w:spacing w:line="500" w:lineRule="exact"/>'
HEADING2_SPACING = '<w:snapToGrid w:val="0"/><w:spacing w:line="440" w:lineRule="exact"/>'


# ---------------------------------------------------------------- 共用容器部件
CONTENT_TYPES_A = XML_DECL + (
    '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
    '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
    '<Default Extension="xml" ContentType="application/xml"/>'
    '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
    '<Override PartName="/word/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/>'
    '<Override PartName="/word/numbering.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.numbering+xml"/>'
    '<Override PartName="/word/settings.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.settings+xml"/>'
    '</Types>'
)
# B 版無 numbering 部件
CONTENT_TYPES_B = CONTENT_TYPES_A.replace(
    '<Override PartName="/word/numbering.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.numbering+xml"/>', ''
)

RELS_ROOT = XML_DECL + (
    '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
    f'<Relationship Id="rId1" Type="{REL}/officeDocument" Target="word/document.xml"/>'
    '</Relationships>'
)

DOC_RELS_A = XML_DECL + (
    '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
    f'<Relationship Id="rId1" Type="{REL}/styles" Target="styles.xml"/>'
    f'<Relationship Id="rId2" Type="{REL}/numbering" Target="numbering.xml"/>'
    f'<Relationship Id="rId3" Type="{REL}/settings" Target="settings.xml"/>'
    '</Relationships>'
)
DOC_RELS_B = XML_DECL + (
    '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
    f'<Relationship Id="rId1" Type="{REL}/styles" Target="styles.xml"/>'
    f'<Relationship Id="rId3" Type="{REL}/settings" Target="settings.xml"/>'
    '</Relationships>'
)

SETTINGS = XML_DECL + (
    f'<w:settings {W}>'
    '<w:defaultTabStop w:val="480"/>'
    '<w:compat>'
    '<w:compatSetting w:name="compatibilityMode" w:uri="http://schemas.microsoft.com/office/word" w:val="15"/>'
    '</w:compat>'
    '</w:settings>'
)


# ---------------------------------------------------------------- styles.xml
def rfonts(name):
    return f'<w:rFonts w:ascii="{name}" w:eastAsia="{name}" w:hAnsi="{name}" w:cs="{name}"/>'


# 中文標楷體 + 英文/數字 Times New Roman（表格儲存格用：承辦指定中英分流）
RFONTS_MIXED = (
    f'<w:rFonts w:ascii="Times New Roman" w:eastAsia="{KAI}" '
    'w:hAnsi="Times New Roman" w:cs="Times New Roman"/>'
)

# 第二層 一、二、：號碼仍在 0.5 cm；續行移到兩個 14pt 全形字之後。
CHINESE_TEXT_POSITION = 843
CHINESE_HANGING = 560
CHINESE_INDENT = f'<w:ind w:left="{CHINESE_TEXT_POSITION}" w:hanging="{CHINESE_HANGING}"/>'

# 第三層：14pt「(一)」寬 28pt，原號碼左端 567 + 560 = 正文 1127 twips。
# 後置字元不標示時，編號改靠右至正文起點，首行縮排明寫 0。
# 讓 (一)／(十一) 的右括號同線，長編號向左延伸，所有續行對齊首行正文；
# 不以空白或 Tab 補距，亦不保留舊 900 twips 懸掛造成的續行空格。
CHINESE_PAREN_TEXT_POSITION = 1127
CHINESE_PAREN_INDENT = f'<w:ind w:left="{CHINESE_PAREN_TEXT_POSITION}" w:firstLine="0"/>'

# 第四層：14pt 標楷體「1.」寬 14pt，原左端 850 + 280 = 正文 1130 twips。
# 同第三層以編號右緣對齊正文；1.／10. 皆不加空白，續行與首行同線。
DECIMAL_TEXT_POSITION = 1130
DECIMAL_INDENT = f'<w:ind w:left="{DECIMAL_TEXT_POSITION}" w:firstLine="0"/>'

# 第五層 (1)／(10)：號碼仍在 2 cm，保留原續行縮排。
PAREN_TEXT_POSITION = 1694
PAREN_HANGING = 560  # 28 pt：容納含括號的兩位數字。
PAREN_TABS = f'<w:tabs><w:tab w:val="num" w:pos="{PAREN_TEXT_POSITION}"/></w:tabs>'
PAREN_INDENT = f'<w:ind w:left="{PAREN_TEXT_POSITION}" w:hanging="{PAREN_HANGING}"/>'
PAREN_PARAGRAPH = PAREN_TABS + PAREN_INDENT


def build_styles(with_numbering: bool) -> str:
    # Heading 樣式在 A 版把多層次清單綁進 pPr（numPr）→ 本文只需掛 pStyle
    h1_numpr = '<w:numPr><w:ilvl w:val="0"/><w:numId w:val="1"/></w:numPr>' if with_numbering else ''
    h2_numpr = '<w:numPr><w:ilvl w:val="1"/><w:numId w:val="1"/></w:numPr>' if with_numbering else ''
    h3_numpr = '<w:numPr><w:ilvl w:val="2"/><w:numId w:val="1"/></w:numPr>' if with_numbering else ''
    h4_numpr = '<w:numPr><w:ilvl w:val="3"/><w:numId w:val="1"/></w:numPr>' if with_numbering else ''
    h5_numpr = '<w:numPr><w:ilvl w:val="4"/><w:numId w:val="1"/></w:numPr>' if with_numbering else ''

    # 內文子清單（ListBody1-4）與章節共用 numId=1，對應全文第 2-5 層。
    # 用於 renderer 把內文段落裡內嵌的 一、/(一)/1./(1) 標號斷行後交給 Word 自動編號。
    lb1_numpr = '<w:numPr><w:ilvl w:val="1"/><w:numId w:val="1"/></w:numPr>' if with_numbering else ''
    lb2_numpr = '<w:numPr><w:ilvl w:val="2"/><w:numId w:val="1"/></w:numPr>' if with_numbering else ''
    lb3_numpr = '<w:numPr><w:ilvl w:val="3"/><w:numId w:val="1"/></w:numPr>' if with_numbering else ''
    lb4_numpr = '<w:numPr><w:ilvl w:val="4"/><w:numId w:val="1"/></w:numPr>' if with_numbering else ''

    styles = [
        # docDefaults：CJK 標楷體、Latin Times New Roman、預設 14pt
        '<w:docDefaults><w:rPrDefault><w:rPr>'
        '<w:rFonts w:ascii="Times New Roman" w:eastAsia="標楷體" w:hAnsi="Times New Roman" w:cs="Times New Roman"/>'
        '<w:sz w:val="28"/><w:szCs w:val="28"/>'
        '<w:lang w:val="en-US" w:eastAsia="zh-TW" w:bidi="ar-SA"/>'
        '</w:rPr></w:rPrDefault><w:pPrDefault/></w:docDefaults>',

        # Normal（內文基底）：標楷體 14pt、左右對齊、行距 atLeast 0（繞過 docGrid 18pt 格線）
        # Heading2 固定 22pt；BodyText／ListBody1-4 固定 25pt。
        # 人工版第21報內文 pPr 為 line=0 atLeast（緊、繞過 docGrid 18pt 格線）；
        # 其餘標題保留 line320 atLeast；第二階關閉格線吸附，避免續行被拉成 36pt。
        '<w:style w:type="paragraph" w:default="1" w:styleId="Normal">'
        '<w:name w:val="Normal"/><w:qFormat/>'
        '<w:pPr><w:spacing w:line="0" w:lineRule="atLeast"/><w:jc w:val="both"/></w:pPr>'
        f'<w:rPr>{rfonts(KAI)}<w:sz w:val="28"/><w:szCs w:val="28"/></w:rPr>'
        '</w:style>',

        '<w:style w:type="character" w:default="1" w:styleId="DefaultParagraphFont">'
        '<w:name w:val="Default Paragraph Font"/><w:uiPriority w:val="1"/><w:semiHidden/><w:unhideWhenUsed/></w:style>',

        # Title（主標題）：標楷體 16pt 粗、置中、line320 atLeast
        '<w:style w:type="paragraph" w:styleId="Title">'
        '<w:name w:val="Title"/><w:basedOn w:val="Normal"/><w:next w:val="Normal"/><w:qFormat/><w:uiPriority w:val="10"/>'
        '<w:pPr><w:spacing w:line="320" w:lineRule="atLeast"/><w:jc w:val="center"/><w:outlineLvl w:val="9"/></w:pPr>'
        f'<w:rPr>{rfonts(KAI)}<w:b/><w:bCs/><w:sz w:val="32"/><w:szCs w:val="32"/></w:rPr>'
        '</w:style>',

        # Subtitle（副標 / 統計截止時間）：標楷體 12pt、靠右
        '<w:style w:type="paragraph" w:styleId="Subtitle">'
        '<w:name w:val="Subtitle"/><w:basedOn w:val="Normal"/><w:next w:val="Normal"/><w:qFormat/><w:uiPriority w:val="11"/>'
        '<w:pPr><w:spacing w:line="320" w:lineRule="atLeast"/><w:jc w:val="right"/></w:pPr>'
        f'<w:rPr>{rfonts(KAI)}<w:sz w:val="24"/><w:szCs w:val="24"/></w:rPr>'
        '</w:style>',

        # Heading1（第一層 壹、貳）：標楷體 16pt 粗、左右對齊、對齊位置 0cm（號碼位置 0 twips）
        '<w:style w:type="paragraph" w:styleId="Heading1">'
        '<w:name w:val="heading 1"/><w:basedOn w:val="Normal"/><w:next w:val="Heading1"/><w:qFormat/><w:uiPriority w:val="9"/>'
        f'<w:pPr>{h1_numpr}<w:spacing w:line="320" w:lineRule="atLeast"/><w:ind w:left="0" w:firstLine="0"/><w:jc w:val="both"/><w:outlineLvl w:val="0"/></w:pPr>'
        f'<w:rPr>{rfonts(KAI)}<w:b/><w:bCs/><w:sz w:val="32"/><w:szCs w:val="32"/></w:rPr>'
        '</w:style>',

        # Heading2（第二層 一、二）：14pt 粗、固定 22pt 行距；號碼位置 283，續行 843 twips。
        '<w:style w:type="paragraph" w:styleId="Heading2">'
        '<w:name w:val="heading 2"/><w:basedOn w:val="Normal"/><w:next w:val="Heading2"/><w:qFormat/><w:uiPriority w:val="9"/>'
        f'<w:pPr>{h2_numpr}{HEADING2_SPACING}{CHINESE_INDENT}<w:jc w:val="both"/><w:outlineLvl w:val="1"/></w:pPr>'
        f'<w:rPr>{rfonts(KAI)}<w:b/><w:bCs/><w:sz w:val="28"/><w:szCs w:val="28"/></w:rPr>'
        '</w:style>',

        # Heading3（第三層 (一)(二)）：14pt 粗，右括號結尾與正文／續行同線。
        '<w:style w:type="paragraph" w:styleId="Heading3">'
        '<w:name w:val="heading 3"/><w:basedOn w:val="Normal"/><w:next w:val="Heading3"/><w:qFormat/><w:uiPriority w:val="9"/>'
        f'<w:pPr>{h3_numpr}<w:spacing w:line="320" w:lineRule="atLeast"/>{CHINESE_PAREN_INDENT}<w:jc w:val="both"/><w:outlineLvl w:val="2"/></w:pPr>'
        f'<w:rPr>{rfonts(KAI)}<w:b/><w:bCs/><w:sz w:val="28"/><w:szCs w:val="28"/></w:rPr>'
        '</w:style>',

        # Heading4（第四層 1.2.）：14pt，編號句點結尾與正文／續行同線。
        '<w:style w:type="paragraph" w:styleId="Heading4">'
        '<w:name w:val="heading 4"/><w:basedOn w:val="Normal"/><w:next w:val="Heading4"/><w:qFormat/><w:uiPriority w:val="9"/>'
        f'<w:pPr>{h4_numpr}<w:spacing w:line="320" w:lineRule="atLeast"/>{DECIMAL_INDENT}<w:jc w:val="both"/><w:outlineLvl w:val="3"/></w:pPr>'
        f'<w:rPr>{rfonts(KAI)}<w:sz w:val="28"/><w:szCs w:val="28"/></w:rPr>'
        '</w:style>',

        # Heading5（第五層 (1)(2)）：標楷體 14pt、對齊位置 2cm（號碼位置 1134 twips）
        '<w:style w:type="paragraph" w:styleId="Heading5">'
        '<w:name w:val="heading 5"/><w:basedOn w:val="Normal"/><w:next w:val="Heading5"/><w:qFormat/><w:uiPriority w:val="9"/>'
        f'<w:pPr>{h5_numpr}{PAREN_TABS}<w:spacing w:line="320" w:lineRule="atLeast"/>{PAREN_INDENT}<w:jc w:val="both"/><w:outlineLvl w:val="4"/></w:pPr>'
        f'<w:rPr>{rfonts(KAI)}<w:sz w:val="28"/><w:szCs w:val="28"/></w:rPr>'
        '</w:style>',

        # BodyText（內文）：固定 25pt 行距；保留標楷體 14pt、左縮排 850 twips
        '<w:style w:type="paragraph" w:styleId="BodyText">'
        '<w:name w:val="Body Text"/><w:basedOn w:val="Normal"/><w:qFormat/><w:uiPriority w:val="20"/>'
        f'<w:pPr>{BODY_SPACING}<w:ind w:left="850" w:firstLine="0"/></w:pPr>'
        f'<w:rPr>{rfonts(KAI)}<w:sz w:val="28"/><w:szCs w:val="28"/></w:rPr>'
        '</w:style>',

        # ListBody1-4（內文子清單）：基底 Normal（14pt 標楷體、非粗體、無 outlineLvl → 不進大綱），
        # 綁 numId=1 自動編號（A 版）；B 版無 numbering → numPr 空、退回純縮排內文。
        # 與 Heading2-5 共用位置；第三、四層用右對齊編號及零首行縮排，其他層懸掛。
        '<w:style w:type="paragraph" w:styleId="ListBody1">'
        '<w:name w:val="List Body 1"/><w:basedOn w:val="Normal"/><w:qFormat/><w:uiPriority w:val="23"/>'
        f'<w:pPr>{lb1_numpr}{BODY_SPACING}{CHINESE_INDENT}</w:pPr>'
        f'<w:rPr>{rfonts(KAI)}<w:sz w:val="28"/><w:szCs w:val="28"/></w:rPr>'
        '</w:style>',

        '<w:style w:type="paragraph" w:styleId="ListBody2">'
        '<w:name w:val="List Body 2"/><w:basedOn w:val="Normal"/><w:qFormat/><w:uiPriority w:val="23"/>'
        f'<w:pPr>{lb2_numpr}{BODY_SPACING}{CHINESE_PAREN_INDENT}</w:pPr>'
        f'<w:rPr>{rfonts(KAI)}<w:sz w:val="28"/><w:szCs w:val="28"/></w:rPr>'
        '</w:style>',

        '<w:style w:type="paragraph" w:styleId="ListBody3">'
        '<w:name w:val="List Body 3"/><w:basedOn w:val="Normal"/><w:qFormat/><w:uiPriority w:val="23"/>'
        f'<w:pPr>{lb3_numpr}{BODY_SPACING}{DECIMAL_INDENT}</w:pPr>'
        f'<w:rPr>{rfonts(KAI)}<w:sz w:val="28"/><w:szCs w:val="28"/></w:rPr>'
        '</w:style>',

        '<w:style w:type="paragraph" w:styleId="ListBody4">'
        '<w:name w:val="List Body 4"/><w:basedOn w:val="Normal"/><w:qFormat/><w:uiPriority w:val="23"/>'
        f'<w:pPr>{lb4_numpr}{PAREN_TABS}{BODY_SPACING}{PAREN_INDENT}</w:pPr>'
        f'<w:rPr>{rfonts(KAI)}<w:sz w:val="28"/><w:szCs w:val="28"/></w:rPr>'
        '</w:style>',

        # TableText（表格儲存格內文）：中文標楷體 + 英數 Times New Roman、12pt(sz24)、置中
        # 固定欄寬 + 自動換行（Word 表格預設換行，renderer 不設 noWrap）；12pt 寬表列高增加但不溢 A4。
        '<w:style w:type="paragraph" w:styleId="TableText">'
        '<w:name w:val="Table Text"/><w:basedOn w:val="Normal"/><w:qFormat/><w:uiPriority w:val="21"/>'
        '<w:pPr><w:spacing w:line="240" w:lineRule="auto"/><w:jc w:val="center"/></w:pPr>'
        f'<w:rPr>{RFONTS_MIXED}<w:sz w:val="24"/><w:szCs w:val="24"/></w:rPr>'
        '</w:style>',

        # TableHeader（表頭粗體）：承 TableText、加粗、置中、同 12pt + 中英分流字型
        '<w:style w:type="paragraph" w:styleId="TableHeader">'
        '<w:name w:val="Table Header"/><w:basedOn w:val="TableText"/><w:qFormat/><w:uiPriority w:val="22"/>'
        '<w:pPr><w:jc w:val="center"/></w:pPr>'
        f'<w:rPr>{RFONTS_MIXED}<w:b/><w:bCs/><w:sz w:val="24"/><w:szCs w:val="24"/></w:rPr>'
        '</w:style>',
    ]
    return XML_DECL + f'<w:styles {W}>' + ''.join(styles) + '</w:styles>'


# ---------------------------------------------------------------- numbering.xml (A 版)
# lvl0 = 壹貳參（ideographLegalTraditional＝繁體大寫；chineseLegalSimplified 會輸出簡體大寫數字）、
# lvl1 = 一二三（chineseCounting），各接頓號「、」
# 原號碼左端主尺：lvl0~4 = 0 / 0.5 / 1 / 1.5 / 2 cm。
# 第三、四階改以右括號／句點結尾對齊正文；單字編號左端仍約 1／1.5 cm。
#   1 cm = 1440/2.54 ≈ 567 twips
# 所有階層依指定後置字元不標示（suff=nothing），不自動加空白或 Tab。
#   w:suff 依 CT_Lvl schema 必須置於 w:lvlText 之前。
# 同層標題與內文共用主尺；第三、四層編號右緣固定在正文 1127／1130 twips。
# 非懸掛層 firstLine=0 必須明寫，避免 Word 編輯降階時補入預設縮排。
NUMBERING = XML_DECL + (
    f'<w:numbering {W}>'
    '<w:abstractNum w:abstractNumId="0">'
    '<w:multiLevelType w:val="multilevel"/>'
    '<w:lvl w:ilvl="0">'
    '<w:start w:val="1"/><w:numFmt w:val="ideographLegalTraditional"/>'
    '<w:suff w:val="nothing"/><w:lvlText w:val="%1、"/><w:lvlJc w:val="left"/>'
    '<w:pPr><w:ind w:left="0" w:firstLine="0"/></w:pPr>'
    '</w:lvl>'
    '<w:lvl w:ilvl="1">'
    '<w:start w:val="1"/><w:numFmt w:val="chineseCounting"/>'
    '<w:suff w:val="nothing"/><w:lvlText w:val="%2、"/><w:lvlJc w:val="left"/>'
    f'<w:pPr>{CHINESE_INDENT}</w:pPr>'
    '</w:lvl>'
    # lvl2 = (一)(二)(三)：chineseCounting 加括號、無頓號
    '<w:lvl w:ilvl="2">'
    '<w:start w:val="1"/><w:numFmt w:val="chineseCounting"/>'
    '<w:suff w:val="nothing"/><w:lvlText w:val="(%3)"/><w:lvlJc w:val="right"/>'
    f'<w:pPr>{CHINESE_PAREN_INDENT}</w:pPr>'
    '</w:lvl>'
    # lvl3 = 1.2.3.：decimal + 點，後置字元「不標示」
    '<w:lvl w:ilvl="3">'
    '<w:start w:val="1"/><w:numFmt w:val="decimal"/>'
    '<w:suff w:val="nothing"/><w:lvlText w:val="%4."/><w:lvlJc w:val="right"/>'
    f'<w:pPr>{DECIMAL_INDENT}</w:pPr>'
    '</w:lvl>'
    # lvl4 = (1)(2)(3)：decimal 加括號
    '<w:lvl w:ilvl="4">'
    '<w:start w:val="1"/><w:numFmt w:val="decimal"/>'
    '<w:suff w:val="nothing"/><w:lvlText w:val="(%5)"/><w:lvlJc w:val="left"/>'
    f'<w:pPr>{PAREN_PARAGRAPH}</w:pPr>'
    '</w:lvl>'
    '</w:abstractNum>'
    '<w:num w:numId="1"><w:abstractNumId w:val="0"/></w:num>'
    '</w:numbering>'
)


# ---------------------------------------------------------------- document.xml
SECTPR = (
    '<w:sectPr>'
    '<w:pgSz w:w="11906" w:h="16838"/>'
    '<w:pgMar w:top="1247" w:right="1134" w:bottom="1247" w:left="1134" w:header="851" w:footer="992" w:gutter="0"/>'
    '<w:cols w:space="425"/>'
    '<w:docGrid w:type="lines" w:linePitch="360"/>'
    '</w:sectPr>'
)


def para(style_id, text):
    return (
        '<w:p>'
        f'<w:pPr><w:pStyle w:val="{style_id}"/></w:pPr>'
        f'<w:r><w:t xml:space="preserve">{text}</w:t></w:r>'
        '</w:p>'
    )


def build_document(auto_number: bool) -> str:
    h1 = "【第一層標題】" if auto_number else "壹、【第一層標題】"
    h2 = "【第二層標題】" if auto_number else "一、【第二層標題】"
    body = [
        para("Title", "【報告主標題】"),
        para("Subtitle", "統計截止時間：【yyy/mm/dd hh:mm】"),
        para("Heading1", h1),
        para("Heading2", h2),
        para("BodyText", "【請於此輸入內文段落。】"),
    ]
    return (
        XML_DECL
        + f'<w:document {W}>'
        + '<w:body>'
        + ''.join(body)
        + SECTPR
        + '</w:body></w:document>'
    )


# ---------------------------------------------------------------- 打包
def write_docx(path, auto_number):
    parts = {
        '[Content_Types].xml': CONTENT_TYPES_A if auto_number else CONTENT_TYPES_B,
        '_rels/.rels': RELS_ROOT,
        'word/document.xml': build_document(auto_number),
        'word/_rels/document.xml.rels': DOC_RELS_A if auto_number else DOC_RELS_B,
        'word/styles.xml': build_styles(with_numbering=auto_number),
        'word/settings.xml': SETTINGS,
    }
    if auto_number:
        parts['word/numbering.xml'] = NUMBERING

    order = ['[Content_Types].xml', '_rels/.rels',
             'word/document.xml', 'word/_rels/document.xml.rels',
             'word/styles.xml', 'word/numbering.xml', 'word/settings.xml']
    with zipfile.ZipFile(path, 'w', zipfile.ZIP_DEFLATED) as z:
        for name in order:
            if name in parts:
                z.writestr(name, parts[name].encode('utf-8'))
    print('wrote', path)


if __name__ == '__main__':
    write_docx(os.path.join(OUT_DIR, '範本A_自動編號.docx'), auto_number=True)
    write_docx(os.path.join(OUT_DIR, '範本B_序號placeholder.docx'), auto_number=False)
