# PRISMA flow

Protocol v2. Every number is computed from the project log.

```mermaid
flowchart TD
    db["Records from databases (n = 40)"]
    up["Records uploaded (n = 6)"]
    cs["Records from citation searching (n = 3)"]
    dup["Duplicates removed (n = 4)"]
    scr["Records screened (n = 40)"]
    exc["Records excluded (n = 25)<br/>E1: 20<br/>E2: 5"]
    uns["Unsure (n = 2)"]
    nr["Reports not retrieved (n = 1)"]
    inc["Studies included (n = 13)<br/>with answers: 12"]
    db --> dup
    up --> dup
    dup --> scr
    cs --> scr
    scr --> exc
    scr --> uns
    scr --> inc
    inc --> nr
    wait["Awaiting screening (n = 5)"]
    dup --> wait
```

Screening: 0 screened by the agent and checked by a person, 0 by the agent alone, 0 by people only.
