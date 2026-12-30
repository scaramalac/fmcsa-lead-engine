"""Offline review of already-authorized v1.0 PDF summaries only. Do not expose as an endpoint."""
import argparse
import json
from datetime import date
from pathlib import Path
import re

try:
    from pypdf import PdfReader
except ImportError:  # offline operator dependency — not required by the app or tests
    PdfReader = None

NAMES=('DNS Security','Email Security','Web Security','Brand Protection',
       'Infrastructure Exposure','Compliance Readiness')


def extract(cover,summary,expected):
    cover=' '.join(cover.split())
    summary=' '.join(summary.split())
    if 'EFROS' not in cover or 'PASSIVE_ONLY' not in cover or 'VERSION v1.0' not in cover:
        raise ValueError("Unsupported report type")
    target=re.search(r'\bTARGET ([A-Za-z0-9.-]+) RECIPIENT ',cover)
    when=re.search(r'TESTING DATE (\d{4}-\d{2}-\d{2})\b',cover)
    if not target or not when or target[1].lower()!=expected.lower().strip():
        raise ValueError("Target or date could not be confirmed")
    main=re.search(r'Overall posture is grade ([A-F][+-]?) at (\d{1,3})/100[.] (\d+) actionable findings',summary)
    if not main or int(main[2])>100 or 'Overall '+main[2]+'/100' not in summary:
        raise ValueError("Overall result needs human review")
    areas={}
    for name in NAMES:
        hits=re.findall(re.escape(name)+r' ([A-F][+-]?) (\d{1,3})/100 (\d+) findings?\b',summary)
        if len(hits)!=1 or int(hits[0][1])>100:
            raise ValueError("Unexpected category layout")
        grade,score,items=hits[0]
        areas[name]=dict(grade=grade,score=int(score),listed_items=int(items))
    return {'origin':'Supplied historical report, unverified authorship. Do not merge with public policy score.',
            'domain':target[1],'as_of':date.fromisoformat(when[1]).isoformat(),
            'overall':int(main[2]),'grade':main[1],'actionable_items':int(main[3]),'categories':areas,
            'review_count_difference':sum(x['listed_items'] for x in areas.values())!=int(main[3])}


def read(path,expected):
    if not path.is_file() or not 0<path.stat().st_size<=10*1024*1024:
        raise ValueError("Unsupported size")
    with path.open("rb") as stream:
        if PdfReader is None:
            raise SystemExit('pypdf is required for reading PDF files: pip install pypdf')
        reader=PdfReader(stream,strict=True)
        if reader.is_encrypted or not 3<=len(reader.pages)<=100:
            raise ValueError("Unsupported format")
        return extract(reader.pages[0].extract_text(),reader.pages[2].extract_text(),expected)


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('pdf',type=Path)
    parser.add_argument('--domain',required=True,help='Expected company domain on this private report')
    args=parser.parse_args()
    try:
        print(json.dumps(read(args.pdf,args.domain),indent=2))
    except Exception:
        parser.exit(2,"Unable to verify this report layout or domain. Review the source manually.\n")
