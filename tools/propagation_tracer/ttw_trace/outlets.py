"""Outlet names by domain and language: the forms an attribution sentence uses.

"according to CNN", "по данным Си-эн-эн", "据美国有线电视新闻网报道", "據美國有線電視新聞網報導".
Small on purpose; a case can extend it. Traditional Chinese names are derived from the
Simplified ones with OpenCC unless an entry lists its own.
"""

from __future__ import annotations

from functools import lru_cache
from urllib.parse import urlsplit

from ttw_core.langs import EN, RU, ZH_HANS, ZH_HANT, to_traditional

# domain -> (English names, Simplified Chinese names, Russian names, Traditional overrides)
_T = tuple[list[str], list[str], list[str], list[str]]
OUTLETS: dict[str, _T] = {
    "cnn.com": (
        ["CNN", "Cable News Network"],
        ["美国有线电视新闻网", "美国有线新闻网", "CNN报道"],
        ["Си-эн-эн", "телеканал CNN", "Си-Эн-Эн"],
        [],
    ),
    "reuters.com": (["Reuters"], ["路透社", "路透"], ["Рейтер", "Рейтерс"], []),
    "apnews.com": (
        ["AP", "Associated Press", "The Associated Press"],
        ["美联社"],
        ["Ассошиэйтед Пресс", "Associated Press"],
        [],
    ),
    "afp.com": (["AFP", "Agence France-Presse"], ["法新社"], ["Франс Пресс", "Франс Пресс"], []),
    "bloomberg.com": (["Bloomberg", "Bloomberg News"], ["彭博社", "彭博"], ["Блумберг"], []),
    "nytimes.com": (
        ["The New York Times", "New York Times", "NYT"],
        ["纽约时报"],
        ["Нью-Йорк Таймс"],
        [],
    ),
    "washingtonpost.com": (
        ["The Washington Post", "Washington Post"],
        ["华盛顿邮报"],
        ["Вашингтон Пост"],
        [],
    ),
    "wsj.com": (
        ["The Wall Street Journal", "Wall Street Journal", "WSJ"],
        ["华尔街日报"],
        ["Уолл-стрит джорнал", "Уолл Стрит Джорнал"],
        [],
    ),
    "bbc.com": (["BBC", "BBC News"], ["英国广播公司"], ["Би-би-си"], []),
    "bbc.co.uk": (["BBC", "BBC News"], ["英国广播公司"], ["Би-би-си"], []),
    "theguardian.com": (["The Guardian", "Guardian"], ["卫报"], ["Гардиан"], []),
    "ft.com": (["Financial Times", "FT"], ["金融时报"], ["Файнэншл таймс"], []),
    "politico.com": (["Politico", "POLITICO"], ["政客"], ["Политико"], []),
    "axios.com": (["Axios"], [], ["Аксиос"], []),
    "thehill.com": (["The Hill"], ["国会山报"], ["Хилл"], ["國會山莊報"]),
    "foxnews.com": (["Fox News"], ["福克斯新闻"], ["Фокс Ньюс"], ["福斯新聞"]),
    "nbcnews.com": (["NBC News"], ["全国广播公司"], ["Эн-би-си"], []),
    "cbsnews.com": (["CBS News"], ["哥伦比亚广播公司"], ["Си-би-эс"], []),
    "abcnews.go.com": (["ABC News"], ["美国广播公司"], ["Эй-би-си"], []),
    "npr.org": (["NPR"], [], [], []),
    "xinhuanet.com": (["Xinhua", "Xinhua News Agency"], ["新华社", "新华网"], ["Синьхуа"], []),
    "news.cn": (["Xinhua", "Xinhua News Agency"], ["新华社", "新华网"], ["Синьхуа"], []),
    "globaltimes.cn": (["Global Times"], ["环球时报"], ["Глобал таймс", "Хуаньцю шибао"], []),
    "huanqiu.com": (["Global Times"], ["环球时报", "环球网"], ["Хуаньцю шибао"], []),
    "people.com.cn": (["People's Daily"], ["人民日报", "人民网"], ["Жэньминь жибао"], []),
    "cctv.com": (["CCTV", "China Central Television"], ["央视", "中央电视台"], [], []),
    "chinadaily.com.cn": (["China Daily"], ["中国日报"], ["Чайна дейли"], []),
    "scmp.com": (["South China Morning Post", "SCMP"], ["南华早报"], [], []),
    "tass.ru": (["TASS"], ["塔斯社"], ["ТАСС"], []),
    "tass.com": (["TASS"], ["塔斯社"], ["ТАСС"], []),
    "ria.ru": (["RIA Novosti", "RIA"], ["俄新社"], ["РИА Новости"], []),
    "interfax.ru": (["Interfax"], ["国际文传电讯社"], ["Интерфакс"], []),
    "rt.com": (["RT", "Russia Today"], ["今日俄罗斯"], ["RT", "Раша тудей"], []),
    "sputniknews.com": (["Sputnik"], ["卫星通讯社"], ["Спутник"], []),
    "kommersant.ru": (["Kommersant"], ["生意人报"], ["Коммерсантъ", "Коммерсант"], []),
    "lenta.ru": (["Lenta.ru"], [], ["Лента.ру"], []),
    "gizmodo.com": (["Gizmodo"], [], [], []),
    "theverge.com": (["The Verge"], [], [], []),
    "wired.com": (["Wired", "WIRED"], ["连线"], [], []),
    "arstechnica.com": (["Ars Technica"], [], [], []),
    "techcrunch.com": (["TechCrunch"], [], [], []),
    "engadget.com": (["Engadget"], [], [], []),
    "defenseone.com": (["Defense One"], [], [], []),
    "breakingdefense.com": (["Breaking Defense"], [], [], []),
    "militarytimes.com": (["Military Times"], [], [], []),
    "stripes.com": (["Stars and Stripes"], ["星条旗报"], [], []),
    "twz.com": (["The War Zone", "TWZ"], [], [], []),
    "404media.co": (["404 Media"], [], [], []),
    "futurism.com": (["Futurism"], [], [], []),
    "bgr.com": (["BGR"], [], [], []),
    "truthout.org": (["Truthout"], [], [], []),
    "dailymail.co.uk": (["Daily Mail", "MailOnline"], ["每日邮报"], ["Дейли мейл"], []),
    "independent.co.uk": (["The Independent"], ["独立报"], ["Индепендент"], []),
    "telegraph.co.uk": (["The Telegraph", "Daily Telegraph"], ["每日电讯报"], ["Телеграф"], []),
    "newsweek.com": (["Newsweek"], ["新闻周刊"], ["Ньюсуик"], []),
    "businessinsider.com": (["Business Insider", "Insider"], ["商业内幕"], [], []),
    "aljazeera.com": (["Al Jazeera"], ["半岛电视台"], ["Аль-Джазира"], []),
    "dw.com": (["Deutsche Welle", "DW"], ["德国之声"], ["Немецкая волна"], []),
    "france24.com": (["France 24"], ["法国24台"], [], []),
    "nikkei.com": (["Nikkei"], ["日经新闻", "日经"], ["Никкэй"], []),
    "asia.nikkei.com": (["Nikkei Asia", "Nikkei"], ["日经亚洲"], ["Никкэй"], []),
    "cna.com.tw": (["CNA", "Central News Agency"], ["中央社", "中央通讯社"], [], []),
    "ltn.com.tw": (["Liberty Times"], ["自由时报"], [], []),
    "udn.com": (["United Daily News"], ["联合报"], [], []),
    "chinatimes.com": (["China Times"], ["中国时报"], [], []),
}
_SECOND_LEVEL = {"co", "com", "org", "net", "gov", "edu", "ac", "or", "ne", "go"}
_HOST_PREFIXES = ("www.", "m.", "amp.", "mobile.", "edition.", "lite.")
MIN_GENERIC_LABEL = 4


def _host(url: str) -> str:
    host = urlsplit(url if "://" in url else "https://" + url).netloc.lower().split(":")[0]
    changed = True
    while changed:
        changed = False
        for p in _HOST_PREFIXES:
            if host.startswith(p) and host.count(".") >= 2:
                host, changed = host[len(p) :], True
    return host


def registered_domain(url: str) -> str:
    host = _host(url)
    labels = [x for x in host.split(".") if x]
    if len(labels) <= 2:
        return host
    if labels[-2] in _SECOND_LEVEL:
        return ".".join(labels[-3:])
    return ".".join(labels[-2:])


def _entry(url: str) -> _T | None:
    for key in (_host(url), registered_domain(url)):
        if key in OUTLETS:
            return OUTLETS[key]
    return None


@lru_cache(maxsize=512)
def _by_lang(url: str) -> tuple[tuple[str, tuple[str, ...]], ...]:
    e = _entry(url)
    if e is None:
        return ()
    en, hans, ru, hant_extra = e
    hant: list[str] = []
    for n in [*hant_extra, *(to_traditional(x) for x in hans)]:
        if n not in hant:
            hant.append(n)
    return ((EN, tuple(en)), (ZH_HANS, tuple(hans)), (ZH_HANT, tuple(hant)), (RU, tuple(ru)))


def names_by_lang(url: str) -> dict[str, list[str]]:
    """{'en': [...], 'zh-Hans': [...], 'zh-Hant': [...], 'ru': [...]} for a known outlet,
    else {}."""
    return {lang: list(names) for lang, names in _by_lang(url)}


def outlet_name(url: str) -> str:
    """Display name: the first English name of a known outlet, else the domain."""
    e = _entry(url)
    return e[0][0] if e else registered_domain(url)


def generic_label(url: str) -> str | None:
    from ttw_trace.relevance import outlet_label

    label = outlet_label(url if "://" in url else "https://" + url)
    return label if label and len(label) >= MIN_GENERIC_LABEL else None


def aliases_for(
    url: str, extra: list[str] | None = None, langs: list[str] | None = None
) -> list[str]:
    """Every name an attribution sentence may use for the outlet behind a URL, in the
    given languages (all by default). The Latin names are always included: a Russian or
    Chinese page often writes CNN in Latin letters."""
    by = names_by_lang(url)
    names: list[str] = []
    for lang, found in by.items():
        if langs is None or lang in langs or lang == EN:
            for n in found:
                if n not in names:
                    names.append(n)
    if not by:
        label = generic_label(url)
        if label:
            names.append(label)
    for n in extra or []:
        n = n.strip()
        if n and n not in names:
            names.append(n)
    return names
