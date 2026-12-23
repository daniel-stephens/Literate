# PRISMA 2020 flow

Protocol v3. Every number is computed from the project log.

```mermaid
flowchart TD
    subgraph dr [Identification of studies via databases and registers]
    id_db["Records identified from:<br/>Databases (n = 30)<br/>Registers (n = 0)<br/>Scopus #quot;core#quot; &amp; &lt;more>: 30"]
    dup["Records removed before screening:<br/>Duplicate records removed (n = 3)"]
    id_db --> dup
    dup --> dr_scr
    dr_scr["Records screened (n = 25)"]
    dr_exc["Records excluded (n = 10)"]
    dr_scr --> dr_exc
    dr_scr --> dr_sought
    dr_ws["Awaiting screening (n = 2)"]
    dr_sought["Reports sought for retrieval (n = 15)"]
    dr_nr["Reports not retrieved (n = 1)"]
    dr_ass["Reports assessed for eligibility (n = 13)"]
    dr_rx["Reports excluded (n = 4)<br/>Not a trial: 3<br/>other: 1"]
    dr_sought --> dr_nr
    dr_sought --> dr_ass
    dr_ass --> dr_rx
    dr_ass --> inc
    dr_wa["Awaiting assessment (n = 1)"]
    dr_sought --> dr_wa
    dr_un["Reports still unsure (n = 1)"]
    dr_ass --> dr_un
    dup --> dr_ws
    end
    subgraph om [Identification of studies via other methods]
    id_om["Records identified from:<br/>Uploads (n = 5)<br/>Citation searching (n = 4)<br/>Websites and other sources (n = 2)<br/>A website: 2"]
    id_om --> om_scr
    om_scr["Records screened (n = 11)"]
    om_exc["Records excluded (n = 5)"]
    om_scr --> om_exc
    om_scr --> om_sought
    om_sought["Reports sought for retrieval (n = 6)"]
    om_nr["Reports not retrieved (n = 0)"]
    om_ass["Reports assessed for eligibility (n = 6)"]
    om_rx["Reports excluded (n = 2)<br/>Wrong population: 2"]
    om_sought --> om_nr
    om_sought --> om_ass
    om_ass --> om_rx
    om_ass --> inc
    end
    inc["Studies included in review (n = 11)<br/>Reports of included studies (n = 12)"]
```

Records identified by other methods (uploads that matched no imported record, and citation searching) were screened on title and abstract like the others, so that column also shows records screened and excluded. Records with a final *unsure* at title and abstract went on to full text. Each full-text exclusion has one reason: the first exclusion criterion that applies, in protocol order, or *other*.
