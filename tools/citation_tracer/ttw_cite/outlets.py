"""Outlet names by domain: the forms an attribution sentence uses ("according to CNN",
"据美国有线电视新闻网报道"). Small on purpose; a case can extend it with --outlet-alias."""

from __future__ import annotations

from ttw_trace.relevance import outlet_label

from ttw_cite.urls import registered_domain

ALIASES: dict[str, list[str]] = {
    "cnn.com": ["CNN", "Cable News Network", "美国有线电视新闻网", "美國有線電視新聞網", "CNN报道"],
    "reuters.com": ["Reuters", "路透社", "路透"],
    "gizmodo.com": ["Gizmodo"],
    "apnews.com": ["AP", "Associated Press", "The Associated Press", "美联社", "美聯社"],
    "nytimes.com": ["The New York Times", "New York Times", "NYT", "纽约时报", "紐約時報"],
    "washingtonpost.com": ["The Washington Post", "Washington Post", "华盛顿邮报", "華盛頓郵報"],
    "wsj.com": [
        "The Wall Street Journal",
        "Wall Street Journal",
        "WSJ",
        "华尔街日报",
        "華爾街日報",
    ],
    "bbc.com": ["BBC", "BBC News", "英国广播公司", "英國廣播公司"],
    "bbc.co.uk": ["BBC", "BBC News", "英国广播公司", "英國廣播公司"],
    "theguardian.com": ["The Guardian", "Guardian", "卫报", "衛報"],
    "bloomberg.com": ["Bloomberg", "Bloomberg News", "彭博社", "彭博"],
    "ft.com": ["Financial Times", "FT", "金融时报", "金融時報"],
    "politico.com": ["Politico", "POLITICO"],
    "axios.com": ["Axios"],
    "thehill.com": ["The Hill"],
    "foxnews.com": ["Fox News"],
    "nbcnews.com": ["NBC News"],
    "cbsnews.com": ["CBS News"],
    "abcnews.go.com": ["ABC News"],
    "npr.org": ["NPR"],
    "xinhuanet.com": ["Xinhua", "新华社", "新華社", "新华网"],
    "news.cn": ["Xinhua", "新华社", "新華社", "新华网"],
    "globaltimes.cn": ["Global Times", "环球时报", "環球時報"],
    "scmp.com": ["South China Morning Post", "SCMP", "南华早报", "南華早報"],
    "theverge.com": ["The Verge"],
    "wired.com": ["Wired", "WIRED"],
    "arstechnica.com": ["Ars Technica"],
    "techcrunch.com": ["TechCrunch"],
    "engadget.com": ["Engadget"],
    "defenseone.com": ["Defense One"],
    "breakingdefense.com": ["Breaking Defense"],
    "militarytimes.com": ["Military Times"],
    "stripes.com": ["Stars and Stripes"],
    "twz.com": ["The War Zone", "TWZ"],
    "404media.co": ["404 Media"],
    "futurism.com": ["Futurism"],
    "bgr.com": ["BGR"],
    "truthout.org": ["Truthout"],
    "dailymail.co.uk": ["Daily Mail", "MailOnline"],
    "independent.co.uk": ["The Independent"],
    "telegraph.co.uk": ["The Telegraph", "Daily Telegraph"],
    "newsweek.com": ["Newsweek"],
    "businessinsider.com": ["Business Insider", "Insider"],
    "aljazeera.com": ["Al Jazeera", "半岛电视台"],
    "dw.com": ["Deutsche Welle", "DW", "德国之声", "德國之聲"],
    "france24.com": ["France 24"],
    "afp.com": ["AFP", "Agence France-Presse", "法新社"],
    "nikkei.com": ["Nikkei", "日经", "日經"],
    "asia.nikkei.com": ["Nikkei Asia", "Nikkei"],
    "cna.com.tw": ["CNA", "中央社", "中央通讯社", "中央通訊社"],
    "ltn.com.tw": ["Liberty Times", "自由时报", "自由時報"],
    "udn.com": ["United Daily News", "联合报", "聯合報"],
    "chinatimes.com": ["China Times", "中国时报", "中國時報"],
}

MIN_GENERIC_LABEL = 4


def outlet_name(url: str) -> str:
    """Display name for an outlet: the first alias for a known domain, else the domain."""
    dom = registered_domain(url)
    host = url.split("://", 1)[-1].split("/", 1)[0].lower()
    host = host[4:] if host.startswith("www.") else host
    for key in (host, dom):
        if ALIASES.get(key):
            return ALIASES[key][0]
    return dom


def aliases_for(url: str, extra: list[str] | None = None) -> list[str]:
    """Every name an attribution sentence may use for the outlet behind a URL."""
    dom = registered_domain(url)
    host = url.split("://", 1)[-1].split("/", 1)[0].lower()
    host = host[4:] if host.startswith("www.") else host
    names: list[str] = []
    for key in (host, dom):
        for n in ALIASES.get(key, []):
            if n not in names:
                names.append(n)
    if not names:
        label = outlet_label(url if "://" in url else "https://" + url)
        if label and len(label) >= MIN_GENERIC_LABEL:
            names.append(label)
    for n in extra or []:
        n = n.strip()
        if n and n not in names:
            names.append(n)
    return names
