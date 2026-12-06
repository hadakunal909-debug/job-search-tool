import db, sys, collections
from urllib.parse import urlsplit
import scraper.score_jobs as sj
hosts=sys.argv[1:]
jobs=db._fetch_all(db.TABLE,{"select":"url,title,is_active","is_active":"eq.true"})
jd={r["url"]:r.get("jd_chars") or 0 for r in db._fetch_all(db.JD_TABLE,{"select":"url,jd_chars"})}
for h in hosts:
    rs=[j for j in jobs if urlsplit(j["url"]).hostname==h and jd.get(j["url"],0)<400][:3]
    for j in rs:
        u,t,d=sj.detail_jd(j["url"]); print(h,j["url"][:110],"|",j["title"][:40],"->",len(t or ""),repr((t or "")[:100]))
