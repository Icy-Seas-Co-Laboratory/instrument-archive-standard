"""Review evidence only: SOURCE_ROOT OUTPUT_DIR; requires the installed TAS package."""
from pathlib import Path
from collections import Counter,defaultdict
from datetime import datetime,timezone
import hashlib,json,re,time
from icyseas_telemetry.dpi_profile import iter_source_records
from icyseas_telemetry.dpi_registry import PUBLISHERS,build_configuration
from icyseas_telemetry.config import parse_config
from icyseas_telemetry.parsers import make_parser
from icyseas_telemetry.timeutil import labview_ns,format_ns,parse_ns
import sys
ROOT = Path(sys.argv[1]).expanduser().resolve()
OUTPUT = Path(sys.argv[2]).expanduser().resolve()
if not ROOT.is_dir():
    raise ValueError("Source directory does not exist")
if OUTPUT == ROOT or ROOT in OUTPUT.parents or OUTPUT in ROOT.parents:
    raise ValueError("Output must be separate from the read-only source tree")
OUTPUT.mkdir(parents=True, exist_ok=True)

DAY=86400*10**9
EPOCH_SECONDS=(datetime(1970,1,1)-datetime(1904,1,1)).days*86400

def independent_ns(token):
 m=re.fullmatch(r'([0-9]+)(?:\.([0-9]{1,9}))?',token)
 if not m:raise ValueError('not unsigned decimal seconds at nanosecond precision')
 return (int(m[1])-EPOCH_SECONDS)*10**9+int((m[2] or '').ljust(9,'0'))

def gps_ns(token):
 m=re.fullmatch(r'(\d{2})(\d{2})(\d{2})(?:\.(\d{1,9}))?',token)
 if not m:raise ValueError('not HHMMSS.fraction')
 h,minute,s=map(int,m.groups()[:3])
 if h>=24 or minute>=60 or s>=60:raise ValueError('time outside supported ordinary day')
 return ((h*60+minute)*60+s)*10**9+int((m[4] or '').ljust(9,'0'))

def nearest_day_delta(computer,gps):return (computer-gps+DAY//2)%DAY-DAY//2

def quantile(hist,q):
 n=sum(hist.values());target=max(1,int(n*q+0.999999));acc=0
 for k,v in sorted(hist.items()):
  acc+=v
  if acc>=target:return k

out={'scope':'full numeric timestamp scan of recognized DPI publisher CSVs; application logs inventoried separately','interpretation':'LabVIEW 1904 epoch, zero UTC conversion offset; computer clock is not certified true UTC','epoch_offset_seconds':EPOCH_SECONDS,'files':[],'publishers':{},'application_logs':[]}
files=sorted(ROOT.glob('*/publishers/**/*.csv'))
began=time.monotonic();last_group=None;groups={};previous_files={}
for p in files:
 rel=p.relative_to(ROOT);cruise=rel.parts[0];publisher=p.parent.name;group=cruise+'/'+publisher
 if publisher not in PUBLISHERS:
  out['application_logs'].append({'path':rel.as_posix(),'bytes':p.stat().st_size});continue
 if last_group is not None and group!=last_group:print(f'{last_group}: finished; {time.monotonic()-began:.1f}s',flush=True)
 last_group=group
 pub=PUBLISHERS[publisher];cfg=parse_config(build_configuration(publisher_directories=[publisher],labview_utc_offset_seconds=0).encode());parser=make_parser(cfg.instruments[0].streams[0].parser)
 stats={'path':rel.as_posix(),'bytes':p.stat().st_size,'data_rows':0,'headers':0,'blanks':0,'nondata':0,'numeric_timestamp_errors':0,'conversion_mismatches':0,'roundtrip_mismatches':0,'parser_probes':0,'parser_timestamp_mismatches':0,'schema_mismatch_rows':0,'backward_steps_within_file':0,'duplicate_adjacent_within_file':0,'gaps_over_60s_within_file':0,'widths':Counter(),'gps_residual_ms_histogram':Counter(),'gps_rows':0,'gps_invalid_time':0,'gps_fix_quality':Counter(),'examples':[]}
 before=(p.stat().st_size,p.stat().st_mtime_ns);digest=hashlib.sha256();previous=None;first=None;last=None;observed_widths=set();last_record=None
 try:
  for r in iter_source_records(p,hasher=digest):
   if r.kind!='data':stats[{'header':'headers','blank':'blanks','nondata':'nondata'}[r.kind]]+=1;continue
   stats['data_rows']+=1;stats['widths'][len(r.fields)]+=1;last_record=r
   mismatch=len(r.fields)!=len(pub.fieldnames);stats['schema_mismatch_rows']+=int(mismatch)
   try:
    expected=independent_ns(r.fields[0]);actual=labview_ns(r.fields[0]);stats['conversion_mismatches']+=int(expected!=actual)
   except ValueError as e:
    stats['numeric_timestamp_errors']+=1
    if len(stats['examples'])<4:stats['examples'].append({'line':r.line_number,'error':str(e)})
    continue
   if first is None:first=expected;stats['first_timestamp_text']=r.fields[0];stats['first_line']=r.line_number
   last=expected
   if previous is not None:
    delta=expected-previous
    stats['backward_steps_within_file']+=int(delta<0);stats['duplicate_adjacent_within_file']+=int(delta==0);stats['gaps_over_60s_within_file']+=int(delta>60*10**9)
   previous=expected
   if len(r.fields) not in observed_widths or stats['data_rows']%100000==0:
    stats['parser_probes']+=1;parsed=parser.parse(r.raw_bytes)
    if not mismatch:stats['parser_timestamp_mismatches']+=int(parsed.event_time_ns!=expected or parsed.source_timestamp!=r.fields[0])
    if mismatch and len(stats['examples'])<4:stats['examples'].append({'line':r.line_number,'width':len(r.fields),'diagnostics':parsed.diagnostics})
    stats['roundtrip_mismatches']+=int(parse_ns(format_ns(actual))!=expected);observed_widths.add(len(r.fields))
   if publisher=='GPS Publisher' and len(r.fields)==18 and r.fields[1]=='GPGGA':
    try:
     g=gps_ns(r.fields[2]);residual=nearest_day_delta(expected%DAY,g);stats['gps_residual_ms_histogram'][residual//1000000]+=1;stats['gps_rows']+=1;stats['gps_fix_quality'][r.fields[7]]+=1
     stats['gps_residual_min_ns']=min(stats.get('gps_residual_min_ns',residual),residual);stats['gps_residual_max_ns']=max(stats.get('gps_residual_max_ns',residual),residual)
     sample={'line':r.line_number,'computer_time':format_ns(expected),'gps_time_of_day':r.fields[2],'computer_minus_gps_ns_modulo_day':residual,'fix_quality':r.fields[7]}
     if 'gps_first' not in stats:stats['gps_first']=sample
     stats['gps_last']=sample
    except ValueError:stats['gps_invalid_time']+=1
  if last_record is not None and len(last_record.fields)==len(pub.fieldnames):
   parsed=parser.parse(last_record.raw_bytes);stats['parser_probes']+=1;stats['parser_timestamp_mismatches']+=int(parsed.event_time_ns!=independent_ns(last_record.fields[0]) or parsed.source_timestamp!=last_record.fields[0])
 except Exception as e:stats['scan_error']=f'{type(e).__name__}: {e}'
 stats['sha256']=digest.hexdigest();stats['source_unchanged']=before==(p.stat().st_size,p.stat().st_mtime_ns)
 if first is not None:
  stats['first_computer_time']=format_ns(first);stats['last_computer_time']=format_ns(last)
  if group in previous_files:stats['first_minus_previous_file_last_ns']=first-previous_files[group]
  previous_files[group]=last
  m=re.search(r'(\d{4}-\d{2}-\d{2} \d{2}-\d{2}-\d{2}\.\d+)\.csv$',p.name)
  if m:
   day,clock=m[1].split(' ');label=day+'T'+clock.replace('-',':')+'Z';stats['first_computer_minus_filename_naive_ns']=first-parse_ns(label)
 if stats['gps_rows']:
  stats['gps_residual_median_ms_bucket']=quantile(stats['gps_residual_ms_histogram'],.5);stats['gps_residual_p01_ms_bucket']=quantile(stats['gps_residual_ms_histogram'],.01);stats['gps_residual_p99_ms_bucket']=quantile(stats['gps_residual_ms_histogram'],.99)
 out['files'].append(stats)
 agg=groups.setdefault(group,{'files':0,'bytes':0,'data_rows':0,'headers':0,'blanks':0,'nondata':0,'numeric_timestamp_errors':0,'conversion_mismatches':0,'roundtrip_mismatches':0,'parser_probes':0,'parser_timestamp_mismatches':0,'schema_mismatch_rows':0,'backward_steps_within_file':0,'duplicate_adjacent_within_file':0,'gaps_over_60s_within_file':0,'widths':Counter(),'gps_residual_ms_histogram':Counter(),'gps_rows':0,'gps_invalid_time':0,'gps_fix_quality':Counter(),'scan_errors':0,'changed_sources':0})
 agg['files']+=1
 for k in agg:
  if k in {'files','scan_errors','changed_sources','first_computer_time','last_computer_time','gps_residual_min_ns','gps_residual_max_ns'}:continue
  if isinstance(agg[k],Counter):agg[k].update(stats[k])
  else:agg[k]+=stats[k]
 agg['scan_errors']+=int('scan_error' in stats);agg['changed_sources']+=int(not stats['source_unchanged'])
 for name in ['first_computer_time','last_computer_time']:
  if name in stats:agg[name]=min(agg.get(name,stats[name]),stats[name]) if name.startswith('first') else max(agg.get(name,stats[name]),stats[name])
 if stats['gps_rows']:
  for name in ['gps_residual_min_ns','gps_residual_max_ns']:
   agg[name]=min(agg.get(name,stats[name]),stats[name]) if 'min' in name else max(agg.get(name,stats[name]),stats[name])
 # Commit progress after each source without requiring the entire run to finish.
 out['publishers']=groups;out['seconds']=round(time.monotonic()-began,3)
 (OUTPUT/'publisher-timestamp-audit.json').write_text(json.dumps(out,indent=2))
print(f'Finished {len(out["files"])} telemetry files and inventoried {len(out["application_logs"])} application logs in {time.monotonic()-began:.1f}s',flush=True)

(OUTPUT/"publisher-timestamp-audit.json").write_text(json.dumps(out,indent=2)+"\n")
