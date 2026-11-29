"""2026 九合一選舉 22 縣市長主要候選人（依號次排序）。

資料來源：Yahoo 新聞／商業周刊 2026 九合一選舉 22 縣市長候選人號次完整名單。
"""

KMT = "國民黨"
DPP = "民進黨"
TPP = "民眾黨"
IND = "無黨籍"

# 每筆：(race_key, 縣市名稱, [(號次, 姓名, 政黨), ...])
RACES = [
    ("taipei", "台北市", [(3, "沈伯洋", DPP), (5, "蔣萬安", KMT)]),
    ("newtaipei", "新北市", [(1, "蘇巧慧", DPP), (3, "李四川", KMT)]),
    ("taoyuan", "桃園市", [(1, "黃世杰", DPP), (2, "張善政", KMT)]),
    ("taichung", "台中市", [(1, "何欣純", DPP), (3, "江啟臣", KMT)]),
    ("tainan", "台南市", [(2, "謝龍介", KMT), (3, "陳亭妃", DPP)]),
    ("kaohsiung", "高雄市", [(3, "柯志恩", KMT), (5, "賴瑞隆", DPP)]),
    ("keelung", "基隆市", [(1, "童子瑋", DPP), (3, "謝國樑", KMT)]),
    ("hsinchucity", "新竹市", [(1, "高虹安", IND), (3, "莊競程", DPP)]),
    ("hsinchucounty", "新竹縣", [(1, "鄭朝方", DPP), (2, "徐欣瑩", KMT)]),
    ("miaoli", "苗栗縣", [(1, "陳品安", DPP), (2, "鍾東錦", KMT)]),
    ("changhua", "彰化縣", [(1, "陳素月", DPP), (2, "魏平政", KMT)]),
    ("nantou", "南投縣", [(1, "許淑華", KMT), (2, "温世政", DPP)]),
    ("yunlin", "雲林縣", [(2, "張嘉郡", KMT), (3, "劉建國", DPP)]),
    ("chiayicounty", "嘉義縣", [(1, "吳品叡", IND), (2, "蔡易餘", DPP)]),
    ("chiayicity", "嘉義市", [(3, "張啓楷", TPP), (4, "王美惠", DPP)]),
    ("pingtung", "屏東縣", [(1, "蘇清泉", KMT), (2, "周春米", DPP)]),
    ("yilan", "宜蘭縣", [(1, "林國漳", DPP), (3, "吳宗憲", KMT)]),
    ("hualien", "花蓮縣", [(1, "魏嘉賢", IND), (2, "張峻", IND), (3, "游淑貞", KMT)]),
    ("taitung", "台東縣", [(2, "陳瑩", DPP), (4, "吳秀華", KMT)]),
    ("penghu", "澎湖縣", [(4, "吳淑瑾", DPP), (5, "陳振中", KMT)]),
    ("kinmen", "金門縣", [(2, "李文良", IND), (5, "陳玉珍", KMT)]),
    ("lienchiang", "連江縣", [(1, "王忠銘", KMT), (2, "曹爾元", IND)]),
]

RACE_BY_KEY = {key: (name, cands) for key, name, cands in RACES}


def validate():
    """啟動時自我檢查資料正確性，有錯就直接拋例外。"""
    if len(RACES) != 22:
        raise ValueError(f"縣市數量應為 22，實際為 {len(RACES)}")
    if len(RACE_BY_KEY) != len(RACES):
        raise ValueError("race_key 有重複")
    names = [name for _, name, _ in RACES]
    if len(set(names)) != len(names):
        raise ValueError("縣市名稱有重複")
    for key, name, cands in RACES:
        if not key.isascii() or not key.isalnum():
            raise ValueError(f"race_key 必須是英數字：{key}")
        if not 2 <= len(cands) <= 4:
            raise ValueError(f"{name} 候選人數量不合理：{len(cands)}")
        nums = [c[0] for c in cands]
        if len(set(nums)) != len(nums):
            raise ValueError(f"{name} 號次重複")
