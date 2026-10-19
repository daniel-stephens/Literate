# Recorded connector answers

Real API responses, recorded once (2026-10-19) and replayed by the connector tests through
`httpx2.MockTransport`; no unit test touches the network (AGENTS.md §3). To re-record:

```
curl -sL "https://export.arxiv.org/api/query?search_query=all:%22long%20context%22%20AND%20all:reasoning&start=0&max_results=3" -o arxiv_search.xml
curl -s "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi?db=pubmed&term=large%20language%20model%20evaluation&retmax=3&retmode=json" -o pubmed_esearch.json
curl -s "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/efetch.fcgi?db=pubmed&id=<the three ids from esearch>&retmode=xml" -o pubmed_efetch.xml
curl -s "https://api.openalex.org/works?search=long%20context%20reasoning&per-page=3" -o openalex_search.json
curl -s "https://api.semanticscholar.org/graph/v1/paper/search?query=long%20context%20reasoning%20evaluation&limit=3&fields=title,authors,year,abstract,venue,externalIds,url,openAccessPdf" -o s2_search.json
curl -s "https://api.crossref.org/works?query=long%20context%20reasoning&rows=3" -o crossref_search.json
```

`s2_rate_limited.json` is the body of a real 429 from Semantic Scholar without a key; it took several
tries 20 s apart to record `s2_search.json`.

Re-recording changes the papers; update the assertions in `tests/connectors/test_connectors.py`.

## Synthetic fixtures (IEEE Xplore, Scopus)

`ieee_search.json`, `scopus_search.json` and `scopus_empty.json` are **synthetic**: written by hand
from the documented formats of the IEEE Xplore Metadata API and the Scopus Search API (STANDARD
view), because no valid key was available to record real answers (2026-10-19). Replace them with
recordings when keys exist:

```
curl -s "https://ieeexploreapi.ieee.org/api/v1/search/articles?querytext=long%20context%20reasoning&max_records=2&format=json&apikey=$IEEE_API_KEY" -o ieee_search.json
curl -s -H "X-ELS-APIKey: $SCOPUS_API_KEY" -H "Accept: application/json" "https://api.elsevier.com/content/search/scopus?query=TITLE-ABS-KEY(long%20context%20reasoning)&count=2&view=STANDARD" -o scopus_search.json
```

Check that a recording does not contain the key before committing it. `ieee_developer_inactive.html`
(403) and `scopus_invalid_key.json` (401) are real answers to a request without a key.
