"""PostgreSQL 카탈로그에서 테이블·컬럼·키·FK를 읽어 JSON으로 쓴다. 업무 데이터는 읽지 않는다.
usage: extract.py <psycopg dsn> <out.json>"""
import sys,json,psycopg
c=psycopg.connect(sys.argv[1]).cursor()
q=lambda s:c.execute(s).fetchall()
T={r[0]:dict(cols=[],pk=[],uk=[],fk=[]) for r in q("select tablename from pg_tables where schemaname='public' order by 1")}
for t,n,ty,nn in q("""select c.relname,a.attname,format_type(a.atttypid,a.atttypmod),a.attnotnull from pg_attribute a join pg_class c on c.oid=a.attrelid
 join pg_namespace n on n.oid=c.relnamespace where n.nspname='public' and c.relkind='r' and a.attnum>0 and not a.attisdropped order by 1,a.attnum"""): T[t]['cols'].append([n,ty,not nn])
for t,k,cols,ref,rc,d in q("""select r.relname,k.contype::text,(select array_agg(a.attname order by o) from unnest(k.conkey) with ordinality u(x,o) join pg_attribute a on a.attrelid=k.conrelid and a.attnum=u.x)::text[],
 f.relname,(select array_agg(a.attname) from unnest(k.confkey) u(x) join pg_attribute a on a.attrelid=k.confrelid and a.attnum=u.x)::text[],k.confdeltype::text
 from pg_constraint k join pg_class r on r.oid=k.conrelid left join pg_class f on f.oid=k.confrelid join pg_namespace n on n.oid=r.relnamespace where n.nspname='public' and k.contype in('p','u','f') order by k.conname"""):
    if k=='p': T[t]['pk']=cols
    elif k=='u': T[t]['uk'].append(cols)
    else: T[t]['fk'].append(dict(col=cols,ref=ref,rcol=rc,ondel=d))
# 부분·표현식 고유 색인: 제약이 아니어서 따로 읽는다
for t,cols,pred in q("""select r.relname,(select array_agg(a.attname order by o) from unnest(i.indkey::int2[]) with ordinality u(x,o) join pg_attribute a on a.attrelid=i.indrelid and a.attnum=u.x)::text[],pg_get_expr(i.indpred,i.indrelid)
 from pg_index i join pg_class r on r.oid=i.indrelid join pg_namespace n on n.oid=r.relnamespace where n.nspname='public' and i.indisunique and not exists(select 1 from pg_constraint k where k.conindid=i.indexrelid)"""):
    T[t].setdefault('uix',[]).append([cols,pred])
ver=q("select split_part(version(),' ',2)")[0][0]
json.dump(dict(pg=ver,tables=T),open(sys.argv[2],'w'),ensure_ascii=False,indent=0)
print(ver,len(T),sum(len(x['fk']) for x in T.values()))
