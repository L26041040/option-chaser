"""券商名稱正規化（研究用，不是正式程式）：把不同來源的寫法對到同一個 key。
只做「第一層」：品牌字根＋少數已知別名；對不上的原樣列在報告的「名稱不一致」清單，不硬猜。"""
import re

# (pattern, canonical)；順序即優先順序
_MAP = [
    (r"\b(b\.? ?of ?a|bofa|bank of america|merrill)", "bofa"),
    (r"\b(jp ?morgan|j\.? ?p\.? ?morgan|jpmorgan)", "jpmorgan"),
    (r"morgan stanley", "morganstanley"),
    (r"wells fargo", "wellsfargo"),
    (r"goldman", "goldman"),
    (r"\b(citi\b|citigroup|citibank|smith barney)", "citi"),
    (r"credit suisse|\bcsfb\b", "creditsuisse"),
    (r"deutsche", "deutsche"),
    (r"\bubs\b", "ubs"),
    (r"barclays", "barclays"),
    (r"\brbc\b", "rbc"),
    (r"bernstein", "bernstein"),
    (r"piper", "piper"),
    (r"(key ?banc|key bank|pacific crest)", "keybanc"),
    (r"cowen", "cowen"),
    (r"raymond james", "raymondjames"),
    (r"jefferies", "jefferies"),
    (r"oppenheimer", "oppenheimer"),
    (r"needham", "needham"),
    (r"wedbush", "wedbush"),
    (r"stifel", "stifel"),
    (r"(baird|\bbaird r)", "baird"),
    (r"\bbtig\b", "btig"),
    (r"evercore", "evercore"),
    (r"mizuho", "mizuho"),
    (r"nomura", "nomura"),
    (r"macquarie", "macquarie"),
    (r"canaccord", "canaccord"),
    (r"cantor", "cantor"),
    (r"(truist|suntrust)", "truist"),
    (r"susquehanna", "susquehanna"),
    (r"\bargus\b", "argus"),
    (r"\bcfra\b", "cfra"),
    (r"morningstar", "morningstar"),
    (r"hsbc", "hsbc"),
    (r"\bbmo\b", "bmo"),
    (r"stephens", "stephens"),
    (r"william blair", "williamblair"),
    (r"loop cap", "loop"),
    (r"rosenblatt", "rosenblatt"),
    (r"wolfe", "wolfe"),
    (r"guggenheim", "guggenheim"),
    (r"telsey", "telsey"),
    (r"tigress", "tigress"),
    (r"monness", "monness"),
    (r"\bmkm\b", "mkm"),
    (r"northland", "northland"),
    (r"(exane|bnp)", "bnp"),
    (r"(atlantic equities|redburn)", "redburn"),
    (r"\bkgi\b", "kgi"),
    (r"daiwa", "daiwa"),
    (r"(davidson|d\.? ?a\.? ?davidson)", "davidson"),
    (r"(sanford|sandford)", "bernstein"),
    (r"zacks", "zacks"),
    (r"edward jones", "edwardjones"),
    (r"fundamental res", "fundamental"),
    (r"(rothschild|redburn)", "redburn"),
    (r"(summit|ladenburg|maxim|roth|lake street|craig.?hallum|benchmark|b\.? riley|d\.? ?a\.? davidson|jmp|janney|kbw|compass point|sidoti|dougherty|colliers|east west|weiss|erste|bernstein|aegis|brean|bidu|exane)", None),
]
_STOP = {"securities","capital","markets","research","partners","group","co","inc","llc","global","the","and","lp","ltd",
         "equity","equities","hldgs","holdings","advisors","bank","financial","company","corp","cap","mkt","res","genui","hld","sec"}

def firm_key(name: str) -> str:
    s = (name or "").lower().replace("&", " and ")
    s = re.sub(r"[^a-z0-9. ]+", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    for pat, canon in _MAP:
        if canon and re.search(pat, s):
            return canon
    toks = [t for t in re.sub(r"[.]", "", s).split() if t not in _STOP]
    return toks[0] if toks else s
