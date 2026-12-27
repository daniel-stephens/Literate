Two data extractors read the same papers and answered the same question about each paper. For each item below you get the question id, a REFERENCE answer (from a published review's extraction sheet, often terse) and a CANDIDATE answer. Rate how well the candidate agrees with the reference.

Rubric, one rating per item:
- "correct": the candidate conveys the same information as the reference. Wording, order and level of detail may differ. Extra true-sounding detail that does not contradict the reference is fine. Synonyms count (e.g. "questionnaire" = "survey", "between-groups" = "between-subjects").
- "partly": the candidate overlaps the reference but omits at least one element the reference lists, or adds an element that conflicts with it.
- "wrong": the candidate does not match the reference in substance.
Do not reward length. Judge only agreement with the reference.

The questions:
$questions

Items:
$items

Answer as JSON: {"ratings": [{"id": "...", "rating": "correct|partly|wrong", "why": "at most 15 words"}]}
