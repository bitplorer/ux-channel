# ADR 0001 — Cap is the only truth edge

## Context
Need a single place auditors trust for “may this action run with these args?”

## Decision
Intent + Cap only. Result and trace / flow_id never authorize handlers.

## Consequences
All money/delete paths go through Cap. Multi-step work mints per-step Caps (trace is correlation only).

## Alternatives rejected
Nested Result authority; session cookie as action permission.
