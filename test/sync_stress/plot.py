"""Render the one-room, four-track capacity sweep as a standalone SVG."""
import html
import json
import sys
from pathlib import Path

from summarize import summarize

raw = [summarize(json.loads(line)) for line in Path(sys.argv[1]).read_text().splitlines() if line]
rows = sorted((r for r in raw if (r["mode"], r["rooms"], r["tracks"])==("live", 1, 4)),
              key=lambda r: r["receivers"])
if not rows:
    sys.exit("No live, one-room, four-track data")
w,h = 1040, 580
body = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" viewBox="0 0 {w} {h}">',
        '<rect width="100%" height="100%" fill="#f8fafc"/>']

def label(x,y,s,size=14,color="#142a3e",weight=400,anchor="start"):
    body.append(f'<text x="{x}" y="{y}" fill="{color}" font-family="system-ui,sans-serif" '
                f'font-size="{size}" font-weight="{weight}" text-anchor="{anchor}">{html.escape(str(s))}</text>')

def line(x1,y1,x2,y2,color="#d8e1ea"):
    body.append(f'<line x1="{x1}" y1="{y1}" x2="{x2}" y2="{y2}" stroke="{color}"/>')

nmax = max(1, *(r["receivers"] for r in rows))
def chart(x,y,title,series):
    pw,ph = 390,320
    label(x,y-20,title,22,weight=650)
    overall = max(0.1, *(float(r[k] or 0) for k, _, _ in series for r in rows))
    ceiling = 1 if overall < 1 else 10 if overall < 10 else (int(overall/20)+1)*20
    for i in range(6):
        cy=y+ph-i*ph/5
        line(x,cy,x+pw,cy)
        label(x-10,cy+4,round(ceiling*i/5,1),12,anchor="end")
    xs = sorted({0,nmax,*[int(nmax*i/5) for i in range(1,5)]})
    for n in xs:
        px=x+pw*n/nmax
        line(px,y+ph,px,y+ph+4)
        label(px,y+ph+23,n,12,anchor="middle")
    label(x+pw/2,y+ph+48,"Simulated receivers",13,anchor="middle")
    for j,(k,name,color) in enumerate(series):
        pts=[(x+pw*r["receivers"]/nmax,y+ph-ph*r[k]/ceiling) for r in rows if r[k] is not None]
        points=" ".join(f"{cx:.1f},{cy:.1f}" for cx,cy in pts)
        body.append(f'<polyline points="{points}" fill="none" stroke="{color}" stroke-width="2.5"/>')
        for cx,cy in pts:
            body.append(f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="3.3" fill="{color}"/>')
        label(x+130*j,y+ph+82,name,13,color,600)

label(56,49,"CoSound server load vs. receiver count",28,weight=700)
label(56,78,"Ubuntu loopback · one room · four tracks · no votes or sound playback",15)
chart(93,143,"Average CPU (% of one core)",
      [("web_cpu_pct","App","#1264aa"),("db_cpu_pct","PostgreSQL","#b54622"),("redis_cpu_pct","Redis","#147b64")])
chart(607,143,"Successful requests, p95 (ms)",
      [("clock_p95_ms","Timing probe","#1264aa"),("state_p95_ms","Player state","#b54622")])
body.append("</svg>")
Path(sys.argv[2]).write_text("\n".join(body))
