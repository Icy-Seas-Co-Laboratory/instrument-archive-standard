"""Review evidence only: SOURCE_ROOT OUTPUT_DIR; writes only disposable test archives."""
from pathlib import Path
from tempfile import TemporaryDirectory
from collections import defaultdict
import json
from fastapi.testclient import TestClient
from icyseas_telemetry import Archive
from icyseas_telemetry.api import create_app
from icyseas_telemetry.dpi_profile import iter_source_records
from icyseas_telemetry.dpi_registry import PUBLISHERS,build_configuration
from icyseas_telemetry.timeutil import labview_ns
import sys
ROOT = Path(sys.argv[1]).expanduser().resolve()
OUTPUT = Path(sys.argv[2]).expanduser().resolve()
if not ROOT.is_dir():
    raise ValueError("Source directory does not exist")
if OUTPUT == ROOT or ROOT in OUTPUT.parents or OUTPUT in ROOT.parents:
    raise ValueError("Output must be separate from the read-only source tree")
OUTPUT.mkdir(parents=True, exist_ok=True)

root=ROOT;audit=json.loads((OUTPUT/'publisher-timestamp-audit.json').read_text());out={}
with TemporaryDirectory(prefix='tas-real-clock-roundtrip-') as temp:
 temp=Path(temp)
 for cruise in ['SKQJ22','SKQS22']:
  cfg=temp/(cruise+'.toml');cfg.write_text(build_configuration(deployment_name=cruise,labview_utc_offset_seconds=0))
  a=Archive.create(temp/cruise,cfg,storage_layout='compact');groups=defaultdict(list)
  for f in audit['files']:
   if f['path'].startswith(cruise+'/') and f['data_rows']:groups[Path(f['path']).parent.name].append(f)
  expected={};rejected=0
  with a.writer() as w:
   with w.batch():
    for pub,files in groups.items():
     picks=[files[i] for i in sorted({0,len(files)//2,len(files)-1})]
     for item in picks:
      n=0
      for r in iter_source_records(root/item['path']):
       if r.kind!='data':continue
       provenance={'source_relative_path':item['path'],'ordinal':r.line_number,'sha256':item['sha256']}
       w.append(PUBLISHERS[pub].stream_key,r.raw_bytes,provenance=provenance)
       expected[(item['path'],r.line_number)]=(r.raw_bytes,labview_ns(r.fields[0]) if len(r.fields)==len(PUBLISHERS[pub].fieldnames) else None,r.fields[0]);n+=1
       if n==8:break
   w.seal()
  def check(archive):
   records=archive.records(limit=10000);assert len(records)==len(expected)
   for row in records:
    p=row['source_provenance'];raw,ns,token=expected[(p['source_relative_path'],p['ordinal'])]
    assert row['native_payload']==raw and row['event_time_ns']==ns
    if ns is not None:assert row['source_timestamp']==token
   assert archive.validate()['valid']
   client=TestClient(create_app(archive.root));response=client.get('/v1/records',params={'limit':10000});assert response.status_code==200
   http=response.json();assert len(http)==len(records)
   for row in http:
    p=row['source_provenance'];assert row['event_time_ns']==expected[(p['source_relative_path'],p['ordinal'])][1]
   return len(records)
  live=check(a);dest=temp/(cruise+'-parquet');a.compact(dest,segment_format='parquet',retention='inline');sealed=check(Archive.open(dest))
  out[cruise]={'sampled_source_files':sum(min(3,len(v)) for v in groups.values()),'records':live,'compact_sqlite_exact':True,'parquet_exact':True,'python_and_http_exact_with_lossless_integer_decoder':True,'source_payloads_and_timestamp_text_preserved':True,'records_rejected_by_existing_schema':sum(v[1] is None for v in expected.values()),'structural_validation_passed':True}
(OUTPUT/'storage-roundtrip-audit.json').write_text(json.dumps(out,indent=2));print(json.dumps(out,indent=2))
