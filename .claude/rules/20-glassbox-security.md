---
paths:
  - "packages/orvane/glassbox/**"
  - "packages/orvane/action/**"
  - "apps/gateway/**"
  - "apps/mcp_server/**"
  - "packages/orvane/online/**"
  - "packages/orvane/perception/**"
---

# Security-critical code

This code is the reason users can trust Orvane. Treat every change as a security change.

- **Deny by default.** Unknown tools, sinks, principals or data classes are denied or require confirmation.
- **Untrusted data is a handle.** Content from web, email, files, screen, forwarded messages and MCP clients must be wrapped as a tainted handle (`packages/orvane/glassbox/handles.py`) and must never be interpolated into a privileged prompt.
- **Flow policy is enforced by the interpreter**, never by the model. A tainted value reaching a tier 2 or 3 argument must be denied or confirmed per `flow_policy.yaml`.
- **Capability tokens** are scoped, short-lived and checked at the point of use, not only at planning time.
- **Validate everything at boundaries** with Pydantic models; reject unknown fields (`extra="forbid"`).
- **No shell=True, no eval, no exec, no pickle**, no dynamic imports from user-controlled strings.
- **Paths:** resolve and check against allowed roots after resolving symlinks; reject traversal.
- **Every new security check needs two tests:** one proving the allowed path works and one proving the attack path is blocked. Add attack cases to `tests/safety/`.
- If you are unsure whether something is safe, say so and propose the safer design.
