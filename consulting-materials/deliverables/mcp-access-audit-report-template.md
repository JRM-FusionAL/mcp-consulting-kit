# MCP Access Audit — report template

**Purpose:** client deliverable for the **MCP Access Audit ($2,500 / 5 days)**.
**Output:** one-page executive summary plus a supporting evidence and permissions appendix.
**Review type:** bounded, read-only configuration and evidence review. No penetration test, exploit development, or runtime assurance.

Complete the kickoff scope agreement before the five-day delivery clock starts.
The price and schedule assume the agreed inventory stays within the explicit
limits recorded there. If the discovered inventory exceeds a limit, pause and
agree a revised scope, schedule, and fee before expanding the review. Do not
silently infer a size allowance or quote an unapproved overage.

---

## Cover and scope record

**MCP Access Audit — {{Client}}**  
**Workflow:** {{workflow}} · **Environment:** {{environment}}  
**Review period:** {{from}}–{{to}} · **Prepared by:** Jonathan R Melton, FusionAL · jrm@fusional.dev  
**Client scope owner:** {{name, role}} · **Access basis:** {{read-only access and evidence sources}}

### Kickoff scope agreement

| Scope item | Agreed value |
|---|---|
| Business workflow and trigger | {{one named workflow}} |
| Environment | {{one named environment/account/tenant}} |
| MCP servers / gateways | {{named inventory and maximum count}} |
| Credentials / identities | {{named inventory and maximum count}} |
| Tools / actions | {{named inventory and maximum count}} |
| Evidence sources and review period | {{sources, date range, maximum sample or volume}} |
| Included interviews / walkthroughs | {{count, roles, duration}} |
| Excluded systems and activities | {{other workflows/environments, vendors, tests}} |
| Scope owner and approval date | {{name, role, date}} |

These limits define the fixed scope for this engagement. Anything added later
requires written agreement on revised scope, schedule, and fee before review.

---

## Client deliverable — page 1: executive summary

### Decision

{{In plain language: what access decision the client can make from this review}}

### What we reviewed

{{Workflow, environment, inventory counts, dates, and evidence sources. State
that the review was read-only.}}

### Key observations

| Observation | Status | Evidence reference | Why it matters / limit |
|---|---|---|---|
| {{concise observed fact}} | Verified / Client-reported / Not observable | {{E-##}} | {{bounded implication}} |

Include only observations supported by the appendix. If no material issue was
observed, say so and state what was reviewed; do not manufacture findings or
actions to fill space. An observed access-control weakness may be reported as a
gap when its evidence supports that conclusion. Describe the exact boundary and
the uncertainty; this review does not establish exploitability or impact in
production.

### Recommended next actions

| Order | Action | Evidence / observation | Suggested owner |
|---|---|---|---|
| {{1}} | {{specific action, if warranted}} | {{O-##}} | {{role}} |

List only actions justified by the evidence. No minimum finding or action count.

### Limits of this conclusion

This review covers only the agreed workflow, environment, inventory, and
evidence period above. It was read-only and did not include penetration testing,
exploit development, or assessment under real production traffic. It does not
guarantee that access is safe, complete, or resistant to attack. Vendor-side
systems and items outside the agreed evidence access were not assessed.

---

## Supporting appendix — permissions and evidence

### A. Workflow description

{{One plain-language paragraph naming the agent, trigger, human owner, and
systems it reaches.}}

### B. Permission map

| ID | Credential / identity | Authenticated as | Server scope | Tools / actions | Parameter constraints | Write capability | Audit evidence |
|---|---|---|---|---|---|---|---|
| P-01 | {{name}} | {{identity}} | {{observed scope}} | {{observed list}} | {{observed constraint or none seen}} | {{observed capability}} | {{source, attribution, retention if known}} |

Use `Not observable` for a question the available evidence cannot answer.
Do not convert missing evidence into a verified absence or an assumed control.

### C. Evidence register

| Ref | Status | Source and date | What it supports | Limits / corroboration |
|---|---|---|---|---|
| E-01 | Verified / Client-reported / Not observable | {{configuration, document, interview, log sample, date}} | {{specific claim}} | {{scope, sample, or caveat}} |

Use **Verified** only for facts directly inspected or corroborated in the
agreed evidence. Use **Client-reported** for statements not independently
confirmed. Use **Not observable** when access, telemetry, retention, or evidence
does not permit a conclusion. Keep these labels visible in the permission map
and every observation.

### D. Observations and rationale

For each material observation, state the exact fact, status, evidence reference,
bounded implication, and what remains undetermined.

> **O-01 — {{short title}}**  
> **Status:** {{Verified / Client-reported / Not observable}}  
> **Evidence:** {{E-##}}  
> **Observed:** {{precise fact and location in the agreed workflow}}  
> **Why it matters:** {{bounded access or accountability consequence}}  
> **Not determined:** {{impact, exploitability, use by other workflows, or other limit}}

Do not label an observation a vulnerability unless a separate authorised
assessment establishes that. No vulnerability rating is implied by this review.

### E. Recommended actions

| Order | Action | Addresses | Suggested owner | Dependency / acceptance evidence |
|---|---|---|---|---|
| 1 | {{action supported by O-## or an explicit evidence limitation}} | {{O-## / E-##}} | {{role}} | {{how completion can be confirmed}} |

Actions may address a confirmed weakness, clarify a client-reported statement,
or obtain evidence for an unobservable control. Label which case applies; do not
present an evidence request as proof of a security gap.

### F. Method, exclusions, and remaining limits

- Reviewed the configuration, tool definitions, permission evidence, and
  documented behavior listed in the scope and evidence registers.
- No penetration test, exploit development, source-code audit, load test, or
  red-team exercise was performed.
- No conclusions are made about behavior under real traffic, unreviewed
  environments, other workflows, upstream vendors, or evidence unavailable to
  FusionAL.
- A configuration review cannot guarantee that a workflow will resist attack
  or that every access path has been identified.
- Conclusions are bounded to the exact access and samples described above.

### G. Walkthrough

{{30-minute walkthrough date/link}}. Agenda: decision, observations, evidence,
actions, and unresolved evidence requests.

---

## Internal notes — remove before delivery

- Record actual elapsed time: {{hours}}. If the agreed inventory exceeded a
  limit, document the scope-change decision and do not conceal the overrun.
- Missing evidence is an access request or limitation first. Discuss a monthly
  review only when the client has a usable baseline and recurring changes that
  justify it.
- Separately scoped implementation may follow a confirmed need. Do not imply
  that this read-only review implemented or validated remediation.
