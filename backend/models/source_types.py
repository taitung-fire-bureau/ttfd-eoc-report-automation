"""Evidence Layer 共用的來源類型定義。"""

from typing import Literal


VALID_SOURCE_TYPES = ("CWA_API", "Fire_Dept_Scraper", "Diff_Log")
SourceType = Literal[*VALID_SOURCE_TYPES]
