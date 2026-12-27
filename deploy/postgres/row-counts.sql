-- One line per table: name and exact row count. Compared before and after a major version upgrade.
SELECT tablename || ' ' || (xpath('/row/c/text()', query_to_xml('SELECT count(*) AS c FROM public.' || quote_ident(tablename), false, true, '')))[1]::text
FROM pg_tables WHERE schemaname = 'public' ORDER BY tablename COLLATE "C";
