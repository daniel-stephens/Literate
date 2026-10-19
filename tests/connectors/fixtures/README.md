# Recorded connector answers

Real API responses, recorded once (2026-10-19) and replayed by the connector tests through
`httpx2.MockTransport`; no unit test touches the network (AGENTS.md §3). To re-record:

```
curl -sL "https://export.arxiv.org/api/query?search_query=all:%22long%20context%22%20AND%20all:reasoning&start=0&max_results=3" -o arxiv_search.xml
curl -s "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi?db=pubmed&term=large%20language%20model%20evaluation&retmax=3&retmode=json" -o pubmed_esearch.json
curl -s "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/efetch.fcgi?db=pubmed&id=<the three ids from esearch>&retmode=xml" -o pubmed_efetch.xml
```

Re-recording changes the papers; update the assertions in `tests/connectors/test_connectors.py`.
