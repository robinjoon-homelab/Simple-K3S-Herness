"""검증된 문법과 마스킹 기호만 반환한다. 입력은 해시에도 사용하지 않는다."""
import hashlib
import re

# SQL을 재구성하지 않고 제한된 문법에서 쓰는 토큰만 분류한다.
TOKEN = re.compile(
    r"""(?P<space>[ \t\r\n]+)"""
    r"""|(?P<literal>'(?:[^'\\]|'')*'|[0-9]+(?:\.[0-9]+)?|\$[0-9]+|:[A-Za-z_]\w*|\?)"""
    r'''|(?P<quoted>"(?:[^"\\]|"")+")'''
    r"""|(?P<word>[A-Za-z_]\w*)"""
    r"""|(?P<symbol><>|!=|>=|<=|[=<>.,()*])""",
    re.ASCII,
)
KEYWORDS = set("""
SELECT DISTINCT FROM AS LEFT INNER OUTER JOIN ON WHERE AND OR IS NOT NULL IN LIKE
ORDER BY ASC DESC LIMIT OFFSET ROWS FETCH FIRST ONLY RETURNING VALUES INSERT INTO
UPDATE SET DELETE COUNT GROUP HAVING
""".split())

# i 는 식별자, v 는 리터럴 또는 바인딩이다. 검증을 통과해도 모두 ? 로 바꾼다.
FIELD = r"i(?: \. i){0,2}"
TABLE = rf"{FIELD}(?: (?:AS )?i)?"
VALUE = rf"(?:{FIELD}|v|NULL)"
LIST = r"v(?: , v)*"
ITEM = rf"(?:{VALUE}|\*|COUNT \( (?:\*|{FIELD}) \))(?: AS i)?"
PREDICATE = rf"{FIELD} (?:(?:=|<>|!=|>=|<=|<|>|LIKE) {VALUE}|IS (?:NOT )?NULL|IN \( {LIST} \))"
FILTER = rf"{PREDICATE}(?: (?:AND|OR) {PREDICATE})*"
WHERE = rf"(?: WHERE {FILTER})?"
RETURNING = rf"(?: RETURNING {ITEM}(?: , {ITEM})*)?"
ASSIGN = rf"i = {VALUE}"
ORDER = rf"{FIELD}(?: (?:ASC|DESC))?"
GRAMMAR = {
    "SELECT": re.compile(
        rf"SELECT (?:DISTINCT )?{ITEM}(?: , {ITEM})*"
        rf"(?: FROM {TABLE}(?: (?:(?:LEFT(?: OUTER)?|INNER) )?JOIN {TABLE} ON {FILTER})*)?"
        rf"{WHERE}(?: GROUP BY {FIELD}(?: , {FIELD})*)?(?: HAVING {FILTER})?"
        rf"(?: ORDER BY {ORDER}(?: , {ORDER})*)?(?: LIMIT v)?(?: OFFSET v(?: ROWS)?)?"
        rf"(?: FETCH FIRST v ROWS ONLY)?"
    ),
    "INSERT": re.compile(rf"INSERT INTO {FIELD}(?: \( i(?: , i)* \))? VALUES \( {LIST} \){RETURNING}"),
    "UPDATE": re.compile(rf"UPDATE {TABLE} SET {ASSIGN}(?: , {ASSIGN})*{WHERE}{RETURNING}"),
    "DELETE": re.compile(rf"DELETE FROM {TABLE}{WHERE}{RETURNING}"),
}


def summarize(query, operation):
    grammar = GRAMMAR.get(operation)
    if not grammar or not isinstance(query, str) or len(query) > 8192:
        return "", ""
    tokens = []
    pos = 0
    while pos < len(query):
        match = TOKEN.match(query, pos)
        if not match or len(tokens) >= 256:
            return "", ""
        pos = match.end()
        kind = match.lastgroup
        if kind == "space":
            continue
        if kind == "word":
            word = match.group().upper()
            tokens.append(word if word in KEYWORDS else "i")
        elif kind == "symbol":
            tokens.append(match.group())
        else:
            tokens.append("v" if kind == "literal" else "i")
    if not grammar.fullmatch(" ".join(tokens)):
        return "", ""
    shape = " ".join("?" if token in {"i", "v"} else token for token in tokens)
    return shape, hashlib.sha256(shape.encode("ascii")).hexdigest()[:16]
