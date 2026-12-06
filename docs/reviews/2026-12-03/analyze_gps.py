"""Review evidence only: SOURCE_ROOT OUTPUT_DIR; raw offsets are not corrections."""
from pathlib import Path
from collections import Counter
from datetime import datetime
import json,re,hashlib
from icyseas_telemetry.dpi_profile import iter_source_records
from icyseas_telemetry.timeutil import labview_ns,format_ns
import sys
ROOT = Path(sys.argv[1]).expanduser().resolve()
OUTPUT = Path(sys.argv[2]).expanduser().resolve()
if not ROOT.is_dir():
    raise ValueError("Source directory does not exist")
if OUTPUT == ROOT or ROOT in OUTPUT.parents or OUTPUT in ROOT.parents:
    raise ValueError("Output must be separate from the read-only source tree")
OUTPUT.mkdir(parents=True, exist_ok=True)

DAY=86400*10**9;output={}
def gps_ns(t):
 m=re.fullmatch(r'(\d{2})(\d{2})(\d{2})(?:\.(\d{1,9}))?',t)
 if not m:raise ValueError(t)
 h,n,s=map(int,m.groups()[:3])
 if h>=24 or n>=60 or s>=60:raise ValueError(t)
 return (h*3600+n*60+s)*10**9+int((m[4] or '').ljust(9,'0'))
def med(hist):
 target=(sum(hist.values())+1)//2;n=0
 for key,count in sorted(hist.items()):
  n+=count
  if n>=target:return key
for cruise in ['SKQJ22','SKQS22']:
 bins={};files=[];jumps=[];prev=None
 for p in sorted((ROOT/cruise/'publishers/GPS Publisher').glob('*.csv')):
  first=None;last=None;n=0;file_hist=Counter();bad=0;last_t=None;back=0
  for r in iter_source_records(p):
   if r.kind!='data' or len(r.fields)!=18 or r.fields[1]!='GPGGA':continue
   try:c=labview_ns(r.fields[0]);g=gps_ns(r.fields[2])
   except ValueError:bad+=1;continue
   delta=(c%DAY-g+DAY//2)%DAY-DAY//2
   if prev and abs(delta-prev['residual_ns'])>5*10**9 and len(jumps)<100:jumps.append({'before':prev,'after':{'file':p.name,'line':r.line_number,'computer_ns':c,'residual_ns':delta}})
   prev={'file':p.name,'line':r.line_number,'computer_ns':c,'residual_ns':delta}
   if last_t is not None and c<last_t:back+=1
   last_t=c;n+=1
   item={'line':r.line_number,'computer_time':format_ns(c),'source_timestamp':r.fields[0],'gps_time_of_day':r.fields[2],'residual_ns':delta}
   if first is None:first=item
   last=item;file_hist[delta//1000000]+=1
   key=c//(600*10**9);b=bins.setdefault(key,{'residual_ms_histogram':Counter(),'rows':0,'fix_quality':Counter()});b['residual_ms_histogram'][delta//1000000]+=1;b['rows']+=1;b['fix_quality'][r.fields[7]]+=1
  files.append({'file':p.name,'rows':n,'invalid_gps_times':bad,'backwards_computer_time':back,'first':first,'last':last,'median_residual_ms_bucket':med(file_hist) if n else None})
 compact=[]
 for key,b in sorted(bins.items()):compact.append({'computer_time_bin_start':format_ns(key*600*10**9),'rows':b['rows'],'median_residual_ms_bucket':med(b['residual_ms_histogram']),'min_residual_ms_bucket':min(b['residual_ms_histogram']),'max_residual_ms_bucket':max(b['residual_ms_histogram']),'fix_quality':dict(b['fix_quality'])})
 output[cruise]={'residual_sign':'computer minus GPS time-of-day, wrapped into [-12h,12h); GPS supplies no date','bin_seconds':600,'residual_bucket_ms':1,'files':files,'ten_minute_bins':compact,'residual_jumps_over_5s':jumps}
(OUTPUT/'gps-clock-audit.json').write_text(json.dumps(output,indent=2))
for c,a in output.items():
 print(c,'rows',sum(f['rows'] for f in a['files']),'bins',len(a['ten_minute_bins']),'jumps',len(a['residual_jumps_over_5s']))
 for f in a['files']:
  if f['rows']:print(f['file'],f['rows'],'median_ms',f['median_residual_ms_bucket'],'first',f['first']['residual_ns']/1e9,'last',f['last']['residual_ns']/1e9)
