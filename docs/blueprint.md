# Orvane Blueprint

**A local-first, voice-native, screen-aware AI operating companion that listens, sees, acts, and can prove what it did. Operate your computer by voice or from your phone, safely, with an undo button.**

*Unified edition (v4). This single document replaces Blueprint v1, v2, v3 and the v4 addendum. Where earlier versions conflicted, this edition resolves the conflict and says so.*

---

## How to Use This Document

- **Part I (Sections 1 to 4)** is strategy: why this can win, who it is for, and exactly what ships at launch.
- **Part II (Sections 5 to 8)** is the architecture: how the system works and how the code is laid out.
- **Part III (Sections 9 to 21)** is each subsystem in depth.
- **Part IV (Sections 22 to 26)** is how to build, test and ship it.
- **Part V (Sections 27 to 33)** is growth, community, legal, risks, metrics and your first 30 days.
- **Appendix (Section 34)** has copy-paste templates.

**If you read only one thing:** Section 3 (the wedge) and Section 4 (the Launch 9). Everything else serves them.

---

## Table of Contents

**Part I: Strategy**
1. [The Honest Truth About 100k Stars](#1-the-honest-truth-about-100k-stars)
2. [Market Reality and Positioning](#2-market-reality-and-positioning)
3. [The Wedge: Hero Persona and Hero Workflows](#3-the-wedge-hero-persona-and-hero-workflows)
4. [Feature Catalog and the Launch 9](#4-feature-catalog-and-the-launch-9)

**Part II: Architecture**
5. [System Architecture](#5-system-architecture)
6. [The 21 Architecture Upgrades](#6-the-21-architecture-upgrades)
7. [Project Directory Structure (Monorepo)](#7-project-directory-structure-monorepo)
8. [Technology Stack](#8-technology-stack)

**Part III: Subsystems**
9. [The Voice Engine](#9-the-voice-engine)
10. [Eyes: Screen Understanding and Computer Use](#10-eyes-screen-understanding-and-computer-use)
11. [Hands: Skills, MCP and the Skill Hub](#11-hands-skills-mcp-and-the-skill-hub)
12. [Channels: Message Your Computer](#12-channels-message-your-computer)
13. [Glass Box Security](#13-glass-box-security)
14. [Memory That Compounds](#14-memory-that-compounds)
15. [Online Intelligence and the Cloud Router](#15-online-intelligence-and-the-cloud-router)
16. [Proactive Mode: Sentinel](#16-proactive-mode-sentinel)
17. [The HUD](#17-the-hud)
18. [The First 90 Seconds (Onboarding)](#18-the-first-90-seconds-onboarding)
19. [Clarification and Confidence](#19-clarification-and-confidence)
20. [Global-First: Languages and Hardware](#20-global-first-languages-and-hardware)
21. [Households and Children](#21-households-and-children)

**Part IV: Build and Ship**
22. [SDLC and Release Roadmap](#22-sdlc-and-release-roadmap)
23. [Quality: Testing, Benchmarks and CI/CD](#23-quality-testing-benchmarks-and-cicd)
24. [Agent Reliability Engineering](#24-agent-reliability-engineering)
25. [Distribution Realities](#25-distribution-realities)
26. [Privacy-Preserving Analytics](#26-privacy-preserving-analytics)

**Part V: Growth, Community and Risk**
27. [Growth Plan and Proof Stunts](#27-growth-plan-and-proof-stunts)
28. [Community, Governance, Licensing and Sustainability](#28-community-governance-licensing-and-sustainability)
29. [Naming, Branding and Legal](#29-naming-branding-and-legal)
30. [Risks and Mitigations](#30-risks-and-mitigations)
31. [Success Metrics](#31-success-metrics)
32. [Your First 30 Days](#32-your-first-30-days)
33. [What Changed From Earlier Versions](#33-what-changed-from-earlier-versions)
34. [Appendix: Templates](#34-appendix-templates)

---

# Part I: Strategy

## 1. The Honest Truth About 100k Stars

Nobody can guarantee 100,000 GitHub stars, and any plan that promises it is selling something. Stars come from a repeatable pattern, though, and this blueprint is built around it:

1. **A demo that makes people say "wait, it can do that locally?"** A 60-second video that gets shared.
2. **Five-minute install, three-minute "wow."** If people cannot try it quickly, they star it and never come back, or worse, they leave.
3. **Genuinely useful every day.** Stars spike on launch; retention builds the long tail.
4. **Trust that is proven, not claimed.** An assistant that controls your computer is only adopted if people believe it is safe, and the best way to make them believe it is to let them try to break it.
5. **An ecosystem.** Contributors who write skills bring their own audiences.
6. **Consistent shipping.** Weekly releases, visible roadmap, responsive maintainer.

Treat stars as a lagging indicator of those six things. The rest of this document is how to build them.

**The governing rule of this whole blueprint: build less, prove more.**

---

## 2. Market Reality and Positioning

### 2.1 Who you are up against

Verify this landscape yourself before launch, because it moves monthly.

| Category | Examples of the type | Their strength | Their weakness (your opening) |
|----------|----------------------|----------------|-------------------------------|
| Frontier-lab computer-use agents | Cloud agents from the major AI labs | Best raw reasoning | Cloud-only, your screen leaves your machine, little transparency |
| OS-native assistants | Assistants built into Windows, macOS, Android | Deep OS integration, preinstalled | Closed, vendor-locked, limited extensibility, privacy controversies over screen-history features |
| Open-source agent frameworks | Code-interpreter agents, messaging-first personal agents | Huge communities, fast growth | Security incidents: exposed instances, malicious marketplace skills, raw shell access |
| Local voice stacks | Smart-home voice pipelines, hobby "JARVIS" builds | Private, hackable | Slow, blind to the screen, few real actions |

**The lesson from the last wave of viral agents:** people went wild for agents that *actually do things on their own machine* and that they can *talk to from their phone*. The backlash came from security: instances exposed to the internet, plugins that stole credentials, shell access with no guardrails.

### 2.2 Typical weaknesses and Orvane's answer

| Weakness in typical builds | Orvane's answer |
|----------------------------|-----------------|
| Slow, turn-based voice (3 to 8 seconds, cannot be interrupted) | Full-duplex, interruptible conversation under 800 ms, with a dedicated real-time audio engine |
| Blind: it only knows what you type | Sees your screen and understands the apps you use |
| Dangerous: the model runs raw shell commands | Capability tokens, OS sandboxes, previews and undo for every action |
| Only usable when you sit at the computer | Channels: command and approve from Telegram, Signal, WhatsApp, Matrix or Slack |
| Hard-coded tools only the author maintains | Skills plus MCP client, so it inherits a huge tool ecosystem |
| An island that other AI tools cannot use | Orvane is also an MCP server: other agents get safe eyes and hands through its Glass Box |
| Forgets everything between sessions | Layered memory with provenance, which can also truly forget |
| Says "done!" when the action silently failed | Verified execution: every action is checked against a postcondition |
| "Undo" that cannot undo a sent email | Reversibility classes plus an Outbox with a commit delay ("undo send" for everything) |
| Hijackable by text on a web page or email | Handle-based quarantine: untrusted text never enters the model that can act |
| Voice ID treated as a password | Voice ID only for personalization; risky actions need a real second factor |
| Control panel accidentally exposed to the internet | Refuses to bind to anything but loopback; remote access only through encrypted channels |
| Breaks whenever an app's UI changes | Reliability Ladder: APIs first, pixels last, plus self-healing skills |
| Annoying proactive popups | Attention Manager with an interruption budget |
| English-only, needs a powerful laptop | Code-switching, language packs, an 8 GB floor tier and NPU support |
| No proof it works | Public benchmark plus a standing "Break the Glass Box" bounty |

### 2.3 Positioning

> *The viral thing (an agent that really operates your computer, by voice and from your phone) built the safe way (Glass Box, quarantine, undo, proof).*

**One-line pitch:**

> *"Orvane operates your computer by voice and from your phone. It runs locally, it shows you everything before it acts, and it can undo almost anything. Try to break it: there's a bounty."*

**Tagline candidates:** "Your computer, finally listening." / "Talk. It does. Undo anything." / "Local-first. Voice-first. Undo-first."

---

## 3. The Wedge: Hero Persona and Hero Workflows

Projects that take the internet by storm do one thing so well that people *have* to share it. Orvane's wedge is defined here, and every launch decision serves it.

### 3.1 Hero persona

**"The power user who is curious but cautious."** Developers, analysts, researchers, consultants and students who would love an agent operating their computer but do not trust any of the current ones with their files. They are also the people who write blog posts, post on Hacker News and build skills.

**Secondary persona (the moral and press story):** blind, low-vision and motor-impaired users, for whom voice plus screen understanding can be life-changing (see U17).

### 3.2 Three hero workflows

If a feature does not make one of these flawless, it waits until after launch.

| # | Hero workflow | The spoken or typed line | Why it wins |
|---|---------------|--------------------------|-------------|
| **H1** | "What's this, and fix it" | "What does this error mean? Fix it." | Eyes plus Dev Mode plus verified execution. The universal "wait, it can see my screen?" moment |
| **H2** | "Do the boring thing, with undo" | "Sort my Downloads into folders by type and client." *(then)* "Undo that." | Preview table, verified moves, one-word undo. The safety story in 15 seconds |
| **H3** | "From my phone, while I'm away" | *(in Telegram)* "Send me the latest version of the budget spreadsheet from my laptop." | Channels plus approval button on the phone. The viral loop of messaging your own computer |

### 3.3 The launch thesis

Every README section, post and video repeats one claim:

> **"Orvane operates your computer by voice and from your phone. It runs locally, it shows you everything before it acts, and it can undo almost anything. Try to break it: there's a bounty."**

Before writing more code, put this in the README draft. If it does not excite you, fix the wedge, not the feature list.

---

## 4. Feature Catalog and the Launch 9

The catalog has **99 numbered features**. Only a small subset ships at launch. Numbers are stable so you can reference them in issues and roadmap discussions.

### 4.1 Wave key

| Wave | Meaning |
|------|---------|
| **L** | Launch: part of v1.0 (the Launch 9 below) |
| **W1** | First post-launch quarter: one per weekly or biweekly release, each with a demo clip |
| **W2** | Later post-launch drops |
| **W3** | Moonshot: needs research, hardware, or a larger community |

> **Important rule:** do not build all 99 before launching. Every post-launch feature becomes its own release with a short video, which doubles as your content engine (Section 27). A steady stream of "it can now do X" posts beats one giant launch.

### 4.2 The Launch 9

The minimum set that delivers the three hero workflows at world-class quality.

| # | Launch item | Catalog features included | Serves |
|---|-------------|---------------------------|--------|
| 1 | **Zero-Latency Voice** | 1 (cascaded engine, barge-in; push-to-talk and hotkey first, wake word beta) | H1, H2 |
| 2 | **Eyes** | 2 (accessibility tree, OCR, vision fallback; one OS polished) | H1 |
| 3 | **Glass Box** | 3, 9, 94 (previews, Ledger, Explain-Why, panic phrase, second-factor approvals, security self-audit) | All |
| 4 | **Undo and the Outbox** | 3, 89 | H2, H3 |
| 5 | **Channels** | 87 (Telegram plus one more) | H3 |
| 6 | **Dev Mode** | 41 | H1 |
| 7 | **Skills plus MCP client and server** | 4, 88 | Ecosystem |
| 8 | **HUD and onboarding** | 11, 8, 96 (under 2% idle CPU; the first 90 seconds) | Demo |
| 9 | **Proof** | 12, 91 (OrvaneBench plus Break the Glass Box challenge) | Trust |

**Platform rule:** pick **one tier-1 OS** for launch (macOS is the most demo-friendly and has a good accessibility API; Windows has the largest user base). Ship the other two as clearly labeled beta.

### 4.3 The Core 12

| # | Feature | What it is | Why people share it | Wave |
|---|---------|-----------|---------------------|------|
| 1 | **Zero-Latency Voice** | Streaming speech recognition, semantic turn detection, sentence-by-sentence TTS, barge-in | It feels like talking to a person, not a smart speaker | L |
| 2 | **Eyes** | Reads the screen via accessibility tree plus a vision model: "what's this error?", "fill this form", "summarize this page" | The "it can see my screen" moment | L |
| 3 | **Glass Box** | Every action previewed, logged, explained and, where possible, reversible with "undo that" | Solves the number-one fear about AI that controls computers | L |
| 4 | **Skill Hub** | Skills are small folders (manifest plus code). One-command install. MCP servers work out of the box | Community growth engine | L |
| 5 | **Teach Mode** | Show Orvane a task once ("watch me do this"), it records a reusable skill | Magic demo, real utility | W1 |
| 6 | **Sentinel** | Optional proactive mode: build failures, upcoming meetings, low battery, and offers help | Feels like the movies | W1 |
| 7 | **Compounding Memory** | Episodic, semantic and procedural memory with a viewable, editable memory graph | It gets better the longer you use it | W1 |
| 8 | **Hardware-Aware Install** | `orvane doctor` benchmarks your machine and auto-selects the best local models | Works on an 8 GB laptop and a 4090 alike | L |
| 9 | **Trusted Approvals** | Risky actions require a real second factor (phone biometric, OS prompt, typed code, security key). Voice ID recognizes *who* is speaking for personalization only | Security people respect it, and TV or a cloned voice cannot trigger it | L |
| 10 | **Missions** | Long-running background tasks with progress, budgets and an approval inbox | Moves from assistant to agent | W1 |
| 11 | **HUD** | Always-on-top transparent overlay: waveform, live action trace, Outbox countdowns, approval cards | The screenshot and video that goes viral | L |
| 12 | **OrvaneBench** | Public, reproducible benchmark for local assistants (latency, task success, safety) | Credibility, comparisons, and community competition | L |

### 4.4 Expanded catalog (features 13 to 99)

#### A. Voice and Conversation

| # | Feature | What it does | Wave |
|---|---------|--------------|------|
| 13 | **Follow-up Window** | After answering, keeps listening about 30 seconds without the wake word, then ends gracefully | W1 |
| 14 | **Multilingual Auto-Switch** | Detects each utterance's language, replies in kind, handles mixed-language sentences | W1 |
| 15 | **Whisper Mode** | Speak quietly and it replies quietly (or text-only) | W2 |
| 16 | **Emotion-Aware Tone** | Notices rushed or stressed speech (on device) and switches to short, direct replies | W2 |
| 17 | **Household Profiles** | Recognizes different voices; each person gets their own memory and permissions | W2 |
| 18 | **Live Interpreter** | Real-time two-way spoken translation, fully local | W2 |
| 19 | **Dictate Anywhere** | Hold a hotkey, speak, and clean text is typed into any app | W1 |
| 20 | **Meeting Companion** | Local live transcription, notes, decisions and action items, with a clear recording indicator | W2 |
| 21 | **Read-Aloud with Q&A** | Reads articles or PDFs aloud; interrupt to ask a question, then it resumes | W2 |
| 22 | **Voice Macros** | "Run my standup routine" triggers your own multi-step workflows | W1 |
| 23 | **Voice Personas** | Swappable personality and voice packs, using original or properly licensed voices | W2 |
| 24 | **Ambient Sound Awareness** | Detects doorbells, alarms and timers, then notifies you | W3 |
| 25 | **Repair Commands** | Understands "no, the other one" or "undo that and do it in PDF instead" | W2 |

#### B. Eyes and Screen

| # | Feature | What it does | Wave |
|---|---------|--------------|------|
| 26 | **Screen Memory** | Opt-in, encrypted, local searchable history of what was on screen | W2 |
| 27 | **Guided Tutor Overlay** | Draws arrows and highlights on screen to show where to click | W2 |
| 28 | **Screen Reader Mode** | Full companion for blind and low-vision users | W2 |
| 29 | **Presence Detection** | On-device camera (opt-in) locks the screen when you leave | W2 |
| 30 | **Gesture Control** | Hand gestures for mute, next track, scroll, dismiss | W3 |
| 31 | **Paper-to-Data** | Photograph receipts, forms or whiteboards and get structured data | W2 |
| 32 | **Self-Healing Automations** | If an app's interface changes, vision re-locates the target and repairs the skill | W2 |
| 33 | **Smart Capture** | "Save this" stores the selection with source, time and context | W1 |
| 34 | **Visual Diff** | "What changed since I last looked?" on a page, dashboard or document | W2 |

#### C. Agency and Automation

| # | Feature | What it does | Wave |
|---|---------|--------------|------|
| 35 | **Natural-Language Automations** | "When I join the office Wi-Fi, open my work apps" becomes a trigger, condition and action rule | W1 |
| 36 | **Routine Packs** | Ready-made Morning, Focus, Wind-down and Presentation modes | W2 |
| 37 | **Playbooks** | Recorded workflows exported as shareable files | W2 |
| 38 | **Semantic File Search** | "The lease PDF with the pet clause" | W1 |
| 39 | **Inbox Triage** | Local email summaries, priority sorting and draft replies (sending goes through the Outbox) | W2 |
| 40 | **Calendar Concierge** | Finds meeting slots, drafts invites, spots conflicts | W2 |
| 41 | **Dev Mode** | Controls terminal, editor and git; runs tests, explains failures, applies diffs only after approval | **L** |
| 42 | **Auto-Organizer** | Sorts Downloads, Desktop and photos by rules, with preview and full undo | W2 |
| 43 | **Form and Paperwork Assistant** | Fills repetitive forms and stops before submission | W2 |
| 44 | **Watchers** | Monitors a page, price, file or folder and alerts on change | W2 |
| 45 | **Research Agent** | Multi-source research with citations | W2 |
| 46 | **Crew Mode** | Specialist sub-agents collaborate under the same Glass Box rules | W3 |
| 47 | **Clipboard Intelligence** | Clipboard history, smart transforms, masking of sensitive data | W2 |
| 48 | **Focus Guardian** | Mutes distractions during focus blocks and summarizes what you missed | W2 |
| 49 | **Batch Operations** | "Rename all these by date and client" shown as a preview table first | W2 |

#### D. Memory and Knowledge

| # | Feature | What it does | Wave |
|---|---------|--------------|------|
| 50 | **Memory Time Travel** | "What was I working on last Tuesday afternoon?" | W2 |
| 51 | **People Notes** | Opt-in context about contacts: last conversation, open promises | W2 |
| 52 | **Personal Knowledge Base** | Ask questions over your PDFs, notes and repos locally, with exact citations | W2 |
| 53 | **Writing-Style Profile** | Drafts that sound like you; local and editable | W2 |
| 54 | **Weekly Review** | Opt-in recap of what you did and which loops are open | W2 |
| 55 | **Promise Tracker** | Notices "I'll send that Friday" and reminds you (strictly opt-in) | W3 |

#### E. Trust and Safety

| # | Feature | What it does | Wave |
|---|---------|--------------|------|
| 56 | **Dry-Run Simulator** | Runs risky operations on a sandbox copy first | W2 |
| 57 | **Explain-Why Button** | Every action has a plain-language reason and shows which data it used | W1 |
| 58 | **Privacy Dashboard** | Live indicators for mic, camera, screen and network, plus an access log | W1 |
| 59 | **Panic Phrase and Safe Mode** | One phrase or hotkey stops everything and revokes sessions | W1 |
| 60 | **Secrets Shield** | Detects and redacts passwords and keys; never reads them aloud | W1 |
| 61 | **Per-Skill Firewall** | Each skill's network allowlist, enforced outside the skill | W2 |
| 62 | **Tamper-Evident Audit Log** | Hash-chained journal (with crypto-shredding for deletion) | W2 |
| 63 | **Spending Guardrails** | Hard caps and extra approval for anything involving money or paid APIs | W2 |
| 64 | **Guest Mode** | Limited temporary profile for someone else using your machine | W2 |
| 65 | **Signed Skills and Reproducible Builds** | Supply-chain protection for the Skill Hub | W2 |

*Note: 57, 59 and 60 are listed as W1 for the polished, user-facing versions; their basic forms are part of the launch Glass Box.*

#### F. Platform and Ecosystem

| # | Feature | What it does | Wave |
|---|---------|--------------|------|
| 66 | **Phone Companion** | Talk to your laptop from your phone over an encrypted private link | W2 |
| 67 | **Smart Home Bridge** | Home Assistant and Matter integration | W2 |
| 68 | **Browser Extension** | DOM-level page context and control | W2 |
| 69 | **Public API and SDKs** | Python and JavaScript clients | W2 |
| 70 | **Voice Stack as a Library** | Wake word, streaming STT, TTS and barge-in as a standalone package | W2 |
| 71 | **Headless Server Mode** | Brain on a home server; laptops and phones as thin clients (over the mesh only) | W2 |
| 72 | **Battery-Aware Model Swap** | Smaller models on battery or when hot | W1 |
| 73 | **Offline Knowledge Packs** | Offline encyclopedia, documentation and maps | W2 |
| 74 | **In-HUD Skill Store** | Browse, review permissions and install skills from the HUD | W2 |
| 75 | **Portable Assistant Export** | One command exports memory, skills and settings | W2 |
| 76 | **Wearable and Earbud Support** | Push-to-talk and notifications through headsets and watches | W3 |

#### G. Developer and Power-User

| # | Feature | What it does | Wave |
|---|---------|--------------|------|
| 77 | **Latency Waterfall Viewer** | Where each response's milliseconds went | W1 |
| 78 | **Run Replay** | Replay any agent run step by step from the Ledger | W2 |
| 79 | **Skill Generator** | "Make a skill that does X": drafts and tests it in a sandbox for review | W2 |
| 80 | **Prompt and Persona Versioning** | Diff, roll back and A/B test prompts against OrvaneBench | W2 |
| 81 | **Pipe-Friendly CLI** | `cat error.log \| orvane "explain this"`, with JSON output | W1 |
| 82 | **Personal Eval Suite** | Failures saved as test cases automatically | W2 |

#### H. Fun and Shareable

| # | Feature | What it does | Wave |
|---|---------|--------------|------|
| 83 | **Cinematic Boot and Sound Design** | Original startup sequence, HUD effects and sounds | W1 |
| 84 | **Replay Clip Generator** | Exports a session as a short video or GIF with the HUD | W2 |
| 85 | **Monthly Wrapped** | Shareable recap of hours saved and tasks completed | W2 |
| 86 | **Workshop Mode** | Second-screen dashboard with status, missions and ambient visuals | W2 |

#### I. Reach, Interop and Proof (new in v4)

| # | Feature | What it does | Wave |
|---|---------|--------------|------|
| 87 | **Channel Gateway** | Command and approve Orvane from Telegram, Signal, WhatsApp, Matrix, Slack, Discord, email or SMS (Section 12) | **L** |
| 88 | **Orvane MCP Server** | Exposes screen, UI control, files and Ledger to other agents through the Glass Box (Section 11.3) | **L** |
| 89 | **The Outbox** | Commit delay with a countdown card for every delayable action: "undo send" for everything (U19) | **L** |
| 90 | **Hybrid Cloud Router** | Bring-your-own-key cloud models, routed by data class, with a cost meter (Section 15.4) | W1 |
| 91 | **Break the Glass Box Challenge** | Public prompt-injection bounty environment (Section 27.4) | **L** |
| 92 | **Language Packs and Code-Switching** | Community-maintained grammars, voices and test audio per language (Section 20) | W1 |
| 93 | **Child Profile** | Safe defaults for children on shared machines (Section 21) | W2 |
| 94 | **Security Self-Audit** | `orvane doctor --security` at every start, with a health badge in the HUD (U21) | **L** |
| 95 | **Clarify and Confidence UI** | Numbered on-screen candidates, one-question clarification, confidence indicator (Section 19) | W1 |
| 96 | **First-90-Seconds Onboarding** | Scripted first run with permissions wizard and the undo demo (Section 18) | **L** |
| 97 | **OpenAI-Compatible Local Endpoint** | Existing apps use Orvane's models and tools by changing one URL | W1 |
| 98 | **Skill Detonation Scanner** | Every Hub skill is executed in a canary VM before admission (Section 11.5) | W1 |
| 99 | **Agent-to-Agent Delegation** | Accept tasks from, or delegate to, other agents under the same policy | W3 |

### 4.5 Totals

| Wave | Core 12 | Features 13 to 99 | Total |
|------|---------|-------------------|-------|
| L | 8 | 7 | 15 |
| W1 | 4 | 20 | 24 |
| W2 | 0 | 54 | 54 |
| W3 | 0 | 6 | 6 |
| **Total** | **12** | **87** | **99** |

### 4.6 How to choose what to build next

Score every post-launch feature before it enters the roadmap:

| Criterion | Question | Score 1 to 5 |
|-----------|----------|--------------|
| **Wow** | Would someone share a clip of it? | |
| **Daily use** | Will a normal user use it weekly? | |
| **Trust** | Does it make the assistant safer or more transparent? | |
| **Effort (inverse)** | 5 = a weekend, 1 = a quarter | |
| **Moat** | Is it hard for a competitor to copy quickly? | |

**Priority = Wow + Daily use + Trust + Effort(inverse) + Moat.** Build the highest scores first.

### 4.7 Architecture rules that make 99 features possible

1. **Everything beyond the core is a skill or a package.** The core stays small: voice, cognition, Glass Box, skill loader, channels.
2. **Feature flags** in `config/features.yaml` so users can switch features off and experiments ship safely.
3. **Every feature declares:** capabilities, risk tier, reversibility class, postconditions and an OrvaneBench task that proves it works.
4. **One owner per feature**, listed in `docs/feature-owners.md`.
5. **Deprecation policy:** a feature with no usage and no maintainer is retired after two releases.

### 4.8 The Share Test: the features most likely to make people talk

| Rank | Feature | Why it travels |
|------|---------|----------------|
| 1 | **Channels (87)** | "I texted my laptop and it sent me the file" is instantly understood by everyone |
| 2 | **Break the Glass Box (91)** | Every attempt to break it is content; every fix is a trust story |
| 3 | **Eyes (2)** | "It can see my screen and explain this error" |
| 4 | **Undo and the Outbox (3, 89)** | The safety story that wins every comparison |
| 5 | **Teach Mode (5)** | "I showed it once and it did it forever" |
| 6 | **Replay Clip Generator (84)** | Every user becomes a marketer with one click |
| 7 | **Orvane MCP Server (88)** | "My coding agent can now use my whole desktop, safely" |
| 8 | **Screen Reader Mode (28)** | Real social impact; earns respect and press |
| 9 | **Zero-Latency Voice (1)** | People feel the difference instantly |
| 10 | **Cinematic HUD (11)** | The visual identity that gets screenshotted |

---

# Part II: Architecture

## 5. System Architecture

### 5.1 Layered view

```
┌──────────────────────────────────────────────────────────────────────┐
│  INTERFACES   Voice | HUD | Chat | CLI | Channels (Telegram, Signal, │
│               WhatsApp, Matrix, Slack) | MCP server | Local API      │
└───────────────┬──────────────────────────────────────────────────────┘
┌───────────────▼──────────────────────────────────────────────────────┐
│  REAL-TIME AUDIO ENGINE (separate process): capture, echo cancel,    │
│  VAD, wake word, barge-in cut, stop/panic detection, TTS playback    │
└───────────────┬──────────────────────────────────────────────────────┘
┌───────────────▼──────────────────────────────────────────────────────┐
│  REFLEX LAYER (no LLM): common commands, stop, panic, undo  <100 ms  │
└───────────────┬──────────────────────────────────────────────────────┘
                │ not matched
┌───────────────▼──────────────────────────────────────────────────────┐
│  PERCEPTION   Streaming STT · Speaker recognition · Screen ·         │
│               Accessibility tree · OCR · Vision · Clipboard          │
└───────────────┬──────────────────────────────────────────────────────┘
┌───────────────▼──────────────────────────────────────────────────────┐
│  CONTEXT BROKER   budgeted, ranked, trust-labeled context + tools    │
└───────────────┬──────────────────────────────────────────────────────┘
┌───────────────▼──────────────────────────────────────────────────────┐
│  COGNITION   Router → Reasoner → Deep  (sees only handles for        │
│              untrusted data)  |  Quarantined model (no tools)        │
│  Planner · Missions · Attention Manager · Modes · Sentinel ·         │
│  Cloud Router (data-class aware)                                     │
└───────────────┬──────────────────────────────────────────────────────┘
                │ plan over handles
┌───────────────▼──────────────────────────────────────────────────────┐
│  GLASS BOX   Plan interpreter · Flow policy · Capability tokens ·    │
│              Preview · Second-factor approvals · Egress gate         │
└───────────────┬──────────────────────────────────────────────────────┘
                │ approved + tokens
┌───────────────▼──────────────────────────────────────────────────────┐
│  ACTION PLANE  Reliability Ladder → Act → Verify → Commit/Rollback   │
│                Outbox (commit delay for R2 actions)                  │
│  API · MCP/Skills (Python, WASM) · DOM · A11y · OCR · Vision         │
└───────────────┬──────────────────────────────────────────────────────┘
┌───────────────▼──────────────────────────────────────────────────────┐
│  RESPONSE      Streaming TTS · HUD · Channel replies · Notifications │
└──────────────────────────────────────────────────────────────────────┘
 ═══ THE LEDGER (event-sourced kernel, crypto-shreddable) ═════════════
     Undo · Audit · Replay · Memory · Benchmarks · Replay clips
```

### 5.2 Process topology

```
┌────────────────────────┐   shared-memory ring buffers + IPC   ┌───────────────────────┐
│ orvane-audio (Rust)    │ ◄──────────────────────────────────► │ orvane-daemon (Python)│
│ capture/playback       │  events: speech_start, partial,      │ reflex, cognition,    │
│ AEC, VAD, wake word    │  turn_end, barge_in, stop            │ glass box, skills,    │
│ barge-in cut (<50 ms)  │                                       │ ledger, outbox        │
│ TTS playback queue     │                                       └───┬───────┬───────┬───┘
└────────────────────────┘                                           │       │       │
                                          ┌──────────────────────────▼┐  ┌───▼─────┐ ┌▼──────────────┐
                                          │ model servers             │  │ gateway │ │ mcp_server    │
                                          │ (llama.cpp/Ollama, STT,   │  │ channels│ │ other agents  │
                                          │  TTS, vision, quarantine) │  └─────────┘ └───────────────┘
                                          └───────────────────────────┘
    Skills run in separate sandboxed processes (Python subprocess or WASM), talking over narrow IPC.
```

### 5.3 Design principles

1. **Everything is an event in one Ledger.** Undo, audit, memory, replay and benchmarks are all derived from it (U1).
2. **The model proposes, the policy engine disposes.** The LLM never touches the OS directly.
3. **The model that can act never reads untrusted text.** It plans over handles; a deterministic interpreter enforces data-flow policy (U7).
4. **Tiered cognition.** Most commands never reach an LLM (U2); a tiny model routes; bigger models are called only when needed (U3).
5. **Local by default, cloud by choice, and never for sensitive data** (U14, Section 15.4).
6. **Capabilities, not trust.** Skills, channels and external agents get scoped, short-lived tokens (U8).
7. **Verify, then report.** Orvane never says "done" until a postcondition confirms it (U5).
8. **Be honest about reversibility.** Every action declares whether it can be undone, compensated, delayed, or not (U19).
9. **Voice identifies; it never authorizes.** Risky actions need a real second factor (Section 13.4).
10. **Secure by default, with no exposure switch.** Nothing listens beyond loopback (U21).
11. **Real-time things run in real-time processes.** Audio never waits on Python or a model (U18).
12. **Everything is observable.** Latency, tokens and tool calls are traced locally.

### 5.4 The core loop

```
perceive → build context (untrusted data as handles) → route
   → (reflex | reason + plan over handles)
   → interpreter + flow policy → capability check → preview / second factor
   → act (best ladder rung) → verify postcondition → commit, Outbox, or rollback
   → journal to Ledger → respond (voice, HUD, channel)
```

---

## 6. The 21 Architecture Upgrades

These upgrades are the core of the design. Most cost little extra code when they are in the foundation from day one and are painful to retrofit later.

### 6.1 At a glance

| # | Upgrade | What it does |
|---|---------|--------------|
| U1 | **Event-sourced kernel (the Ledger)** | One append-only, hash-chained, crypto-shreddable log drives undo, audit, replay, memory and debugging |
| U2 | **Reflex layer** | No-LLM deterministic path for common commands in under 100 ms |
| U3 | **Cortex tiers and model scheduler** | Different models for different jobs, scheduled against hardware, battery and heat |
| U4 | **Reliability Ladder** | Always use the most reliable available control method; pixels last |
| U5 | **Verified execution** | Postcondition checked before reporting success; roll back if not |
| U6 | **Context Broker** | Budgeted, ranked, trust-labeled context and tool retrieval |
| U7 | **Handle-based quarantine** | Untrusted content never reaches the model that can act; flow policy enforced by an interpreter |
| U8 | **Capability tokens and OS sandboxes** | Scoped, short-lived, revocable grants plus real OS isolation |
| U9 | **WASM skill runtime** | Language-agnostic, strongly isolated skills |
| U10 | **Durable missions** | Checkpointed, resumable workflows with budgets and an approval inbox |
| U11 | **Memory 2.0** | Provenance, overnight consolidation, decay, conflict handling, real deletion |
| U12 | **Attention Manager** | Decides whether, when and how to interrupt |
| U13 | **Modes** | Work, Dev, Focus, Presentation, Guest, Child bundles of tools and permissions |
| U14 | **Data classes and egress control** | Public, Personal, Sensitive, Secret, enforced at one network chokepoint |
| U15 | **Gated self-improvement** | Changes ship only when proven better by benchmarks, with consent |
| U16 | **Device mesh with CRDT sync** | Laptop, phone and server act as one assistant, consistent even offline |
| U17 | **Accessibility as a requirement** | Tested in CI, reviewed by users with disabilities |
| U18 | **Dual voice engines in a real-time process** | Cascaded or native speech-to-speech, both in a dedicated audio engine |
| U19 | **Reversibility classes and the Outbox** | Honest undo: reversible, compensable, delayable, irreversible |
| U20 | **Model supply chain** | Hash-pinned, license-tagged, non-executable model formats only |
| U21 | **Secure-by-default networking** | Loopback-only binding, no exposure switch, security self-audit at every start |

---

### U1. Event-Sourced Kernel (the Ledger)

**Problem:** In most assistants, logging, undo, memory and debugging are separate systems that disagree with each other.

**Design:** Everything that happens is an immutable **event** appended to one local log: audio turns, transcripts, model calls, proposed actions, approvals, executed actions, results, memory writes. State is *derived* by replaying events.

| Capability | How the Ledger provides it |
|-----------|---------------------------|
| Undo | Each executed action event carries a compensating action |
| Audit | The log is the audit trail (hash-chained, so tampering is detectable) |
| Replay and debugging | Re-run any session against a recorded or new model |
| Memory | Episodic memory is a query over the Ledger |
| Crash recovery | Rebuild state after a crash or power loss by replaying |
| Benchmarks | Real sessions become regression tests |
| Replay Clip Generator (84) | The video is rendered from the event stream |

**Forgetting without breaking the chain: crypto-shredding.** An immutable hash chain cannot have events removed, yet users must be able to truly delete data (and data-protection laws require it). The solution:

1. Each event's sensitive payload is encrypted with a **per-subject key** (per session, per memory item, per contact, per data class).
2. The hash chain covers the **ciphertext plus metadata**, not the plaintext.
3. To forget, **destroy the key**. The chain stays valid and tamper-evident; the content is gone forever.
4. A `redaction` event records *that* something was forgotten (when, by whom, what category), never *what*.
5. Derived data (embeddings, summaries, graph nodes) is tagged with source event IDs and deleted by the projection rebuilder when its key is shredded.

**Retention by data class** (enforced by a key-rotation job, configurable): Secret never enters the Ledger; Sensitive keys expire after 7 days by default; Personal after 90 days; Public indefinitely.

**Event record**

```json
{
  "id": "evt_01J9...",
  "ts": 1760000000.912,
  "session": "ses_42",
  "actor": "user | model:reasoner | skill:files | channel:telegram | agent:mcp:<client> | system",
  "type": "action.executed",
  "data_class": "personal",
  "key_id": "k_ses_42",
  "payload_ct": "base64-ciphertext of {tool, args, result}",
  "meta": { "tool": "files.move", "risk": 1, "reversibility": "R0" },
  "caused_by": "evt_01J8...",
  "taint": ["untrusted:web"],
  "undo_ct": "base64-ciphertext of compensating action",
  "prev_hash": "9f2c...",
  "hash": "b71e..."
}
```

**Files:** `packages/kernel/ledger.py`, `hashchain.py`, `keys.py`, `shred.py`, `projections/` (memory, undo, UI state, `rebuild.py`), `replay.py`.

---

### U2. Reflex Layer (instant, deterministic, no LLM)

**Problem:** Sending "volume down" through an LLM wastes 500 ms and sometimes fails.

**Design:** A grammar and intent-matching layer handles common commands in **under 100 ms with full determinism**: volume, brightness, media, open app, timers, window management, "undo that", "stop".

- Fuzzy matching on app names, learned aliases ("my editor"), per-language grammars from language packs (Section 20).
- The reflex layer is the **safety net**: "stop", "cancel" and the panic phrase never depend on a model. The audio engine detects them too (defense in depth, U18).
- Target: 60 to 70 percent of everyday commands never touch an LLM.

**Files:** `packages/reflex/grammar.py`, `aliases.py`, `intents/*.yaml`.

---

### U3. Cortex Tiers and Model Scheduler

| Tier | Job | Typical model | Latency goal |
|------|-----|---------------|-------------|
| **T0 Reflex** | Common commands | No model | under 100 ms |
| **T1 Router** | Intent, entities, "is this a search question?" | 1B to 4B quantized | under 250 ms |
| **T2 Reasoner** | Planning over handles, tool use, conversation | Best local tool-calling model that fits | first token under 400 ms |
| **T3 Deep** | Long research, coding, background missions | Largest local model, or the Cloud Router for non-sensitive subtasks | minutes, never blocks voice |
| **TQ Quarantine** | Reads untrusted content, typed outputs only, no tools | Small, fast model | runs in parallel with fetching |
| **TV Vision** | Screen understanding | Small vision-language model | on demand |

**Model scheduler:** loads, unloads and keeps models warm based on RAM/VRAM, battery, temperature, NPU availability and current activity. Uses prefix caching and speculative decoding where supported. Battery-Aware Model Swap (72) is a scheduler policy. Hardware tiers and accelerators are in Section 20.3.

**Files:** `packages/cognition/scheduler.py`, `tiers.py`, `profiles/`.

---

### U4. The Reliability Ladder

**Problem:** Clicking pixels is the least reliable way to control a computer, yet many assistants use it first.

| Rung | Method | Reliability | Speed |
|------|--------|-------------|-------|
| 1 | **Native API or CLI** | Highest | Fastest |
| 2 | **MCP server or skill** for the app | Very high | Fast |
| 3 | **Browser DOM** (extension or Playwright) | High | Fast |
| 4 | **Accessibility tree** (UIAutomation, AX, AT-SPI) | Medium-high | Medium |
| 5 | **OCR plus coordinates** | Medium | Medium |
| 6 | **Vision model plus pixel clicks** | Lowest | Slowest |

The planner records which rung worked for each app and prefers it next time, building a personal map of "how to control things on *your* machine" that is hard for anyone else to replicate.

**Files:** `packages/action/ladder.py`, `drivers/`, `app_profiles.py`.

---

### U5. Verified Execution

**Problem:** Assistants say "Done!" when the action silently failed.

```
Plan → Preflight (policy + capability) → Act → Verify (postcondition) → Commit / Outbox / Rollback → Report
```

| Action | Postcondition checked |
|--------|----------------------|
| Move file | Source gone, destination exists, hash matches |
| Open app | Process running and window visible |
| Set volume | Reading the volume back returns the new value |
| Send message | Message appears in Sent (after the Outbox window) |
| Fill form | Fields contain expected values (before submit) |

If verification fails, Orvane retries once on a different ladder rung, then rolls back and says honestly what happened. "I couldn't confirm that it worked" is a feature. The **false-done rate** target is zero (Section 31).

**Files:** `packages/action/verify.py`, per-tool `postcondition` in manifests.

---

### U6. Context Broker

**Problem:** Dumping everything into the prompt makes small local models slow and confused.

| Source | Example |
|--------|---------|
| Time and environment | Date, time, timezone, battery, network state |
| Focus | Active app, window title, selected text (as a handle if untrusted) |
| Conversation | Recent turns, summarized as they age |
| Memory | Top relevant memories with provenance |
| Screen | Only if the request needs it |
| Mode | Current mode's tools and rules |
| Tools | Only the 5 to 15 relevant tool schemas (tool retrieval) |

Each item is ranked, truncated and labeled with its **trust level**. Untrusted items appear only as **handles with type and source** (`$page_1: web page, 2,300 words, summary available`), never as raw text (U7).

**Files:** `packages/cognition/context_broker.py`, `tool_retrieval.py`, `budgeter.py`.

---

### U7. Handle-Based Quarantine (defeating prompt injection)

**Problem:** A web page, email, document, screen text or forwarded chat message can contain hidden instructions. If the model that can *act* reads that text, it can be hijacked. Even passing it a free-text *summary* written by another model leaks the injection, because the summary was written under the attacker's influence.

**Design:** the privileged model plans over **handles, never values**. This follows the "dual LLM" pattern and the stronger capability-based approach from recent research on defeating prompt injection by design (for example DeepMind's CaMeL work).

1. **Privileged model** (Reasoner): sees your instructions, trusted data, and **opaque handles** like `$page_1.summary` or `$email_3.sender`. It never sees their contents.
2. It writes a **plan in a small restricted language** (or constrained JSON): `display($q)`, `files.write("~/Notes/x.md", $q)`.
3. **Quarantined model:** reads untrusted content, has **no tools**, returns **typed, schema-constrained outputs** (enums, numbers, dates, validated emails, bounded strings). Its outputs become new handles and are never inserted into any privileged prompt.
4. A deterministic **plan interpreter** resolves handles and applies the **flow policy** (Appendix 34.6): tainted values may flow to display and speech, and into pre-approved tier 0 and 1 sinks; flowing into tier 2 and 3 arguments (recipients, paths, shell, URLs, payments) is denied or requires confirmation showing the value and its source.
5. **Plain-language confirmation:** "This page asked me to send a file to an address you've never used. Here's the address and where it came from. Send?"

```text
User:     "Summarize this page and save it to my notes."
Planner:  q = quarantine.summarize(page_1)        # returns handle $q
          display($q); files.write("~/Notes/page.md", $q)
Policy:   $q tainted(web) → display: allowed
          files.write path is trusted (from the user), sink pre-approved → allowed, journaled
          The attacker's text never reaches the planner.
```

**Reasoning about untrusted content** ("is this email phishing?") runs entirely inside the quarantined model with a typed verdict output; the planner only sees the verdict enum.

This does not make injection impossible, but it removes the largest attack path and makes the rest visible. Publish the design and invite attacks on it (Section 27.4).

**Files:** `packages/glassbox/quarantine.py`, `handles.py`, `interpreter.py`, `taint.py`, `flow_policy.yaml`, `schemas/quarantine_outputs/`.

---

### U8. Capability Tokens and Real OS Sandboxing

**Problem:** A YAML allowlist checked by the same process that runs the skill is only as strong as that process.

- Skills, channels and external agents receive **capability tokens**, not ambient authority. A token is scoped, short-lived, optionally single-use, and instantly revocable.
- The policy engine mints tokens only after preflight checks and, for higher tiers, approval.
- Skills run in **OS sandboxes**: bubblewrap or Landlock plus seccomp on Linux; App Sandbox profiles on macOS; AppContainer and Job Objects on Windows. Network is denied unless the token grants a specific host.
- Skills talk to the daemon over a narrow IPC channel and never get direct handles to your files or network.

```yaml
token:
  id: cap_7f3a
  principal: skill:files          # or channel:telegram, agent:mcp:<client>
  grant: { action: write, path: "~/Documents/Invoices/**" }
  expires_in: 120s
  uses: 1
  approved_by: user_confirmation(evt_9c1)
```

**Files:** `packages/glassbox/capabilities.py`, `sandbox/{linux,macos,windows}.py`, `ipc.py`.

---

### U9. WASM Skill Runtime

- Skills can be **WebAssembly (WASI) components** written in Rust, Go, JavaScript, C++ and more, running in a memory-safe sandbox with host-granted capabilities.
- Compile once, run on all three operating systems.
- Python skills stay supported in a stricter subprocess sandbox.
- Manifests declare capabilities, reversibility, postconditions and test tasks; the Hub rejects skills missing them.

**Files:** `packages/skills/wasm_host.py`, `packages/skills/sdk/{python,rust,js}/`.

---

### U10. Durable Missions and the Approval Inbox

- Each mission is a state machine **checkpointed to the Ledger after every step**; after a crash, reboot, power cut or update it resumes where it left off.
- **Budgets** (time, tokens, actions, money) and a **supervisor** that stops runaway behavior.
- Approvals go to the **Approval Inbox** in the HUD, phone and channels; other steps continue while waiting.
- "How's the research going?" gets a spoken progress summary.

**Files:** `packages/cognition/missions/{engine,checkpoint,supervisor,inbox}.py`.

---

### U11. Memory 2.0

- **Provenance:** every memory links to the events that created it. "Why do you think I prefer dark mode?" gets a real answer.
- **Overnight Pass:** while idle and plugged in, Orvane merges duplicates, summarizes old episodes, extracts preferences and proposes routines, then shows a short "what I learned" digest for approval.
- **Decay and reinforcement:** unused memories fade; confirmed ones strengthen. Sensitive categories expire faster.
- **Conflict handling:** contradictions are asked about, never silently overwritten (including conflicts between devices, U16).
- **Real deletion:** deleting a memory shreds its keys (U1) and removes everything derived from it.

**Files:** `packages/memory/{provenance,consolidate,decay,conflicts}.py`.

---

### U12. Attention Manager

| Signal | Use |
|--------|-----|
| Calendar and meeting state | Never speak during meetings (silent card instead) |
| Typing or coding activity | Delay non-urgent items until a natural pause |
| Mode | Focus mode allows only urgent categories |
| Urgency and value | Deadline, importance and your past reactions |
| Channel | Sound, speech, HUD card, phone or chat notification, or daily digest |
| Feedback | "Not now" and "never about this" train the policy |

**Interruption budget:** a daily cap that shrinks if you dismiss suggestions often.

**Files:** `packages/cognition/attention.py`.

---

### U13. Modes

```yaml
modes:
  dev:
    tools: [terminal, git, editor, tests, docs-search]
    persona: concise
    attention: low
    permissions: { shell: tier3_confirm, files: ["~/code/**"] }
  focus:
    tools: [timer, notes]
    attention: urgent_only
    mute: [notifications, chat, social]
  presentation:
    tools: [slides, mute-all]
    attention: off
    hud: hidden
  guest:
    tools: [media, search]
    memory: off
    channels: off
    permissions: read_only
  child:
    tools: [media, search_filtered, timers, homework_help]
    memory: minimal
    channels: off
    permissions: { max_tier: 1 }
```

Modes keep each context's permissions tight: a guest or child can never touch your files.

---

### U14. Data Classes and Egress Control

| Class | Examples | May leave the device? | May be stored? |
|-------|----------|----------------------|----------------|
| **Public** | Web search results | Yes | Yes |
| **Personal** | Preferences, calendar | Only to a cloud model you explicitly enabled for Personal data | Yes, local, encrypted, expiring (90 days default) |
| **Sensitive** | Screen text, files, messages | **No**, local models only, even when cloud is enabled | Local, encrypted, expiring (7 days default) |
| **Secret** | Passwords, keys, tokens | **Never**; never spoken or logged | Only in the OS keychain |

All network traffic passes through one **egress gate**, which enforces classes and feeds the Privacy Dashboard (58). Privacy becomes a verifiable property anyone can audit.

**Files:** `packages/glassbox/egress_gate.py`, `data_classes.py`, `classifiers/`.

---

### U15. Gated Self-Improvement

1. **Capture:** failures and corrections become test cases (Personal Eval Suite, 82).
2. **Propose:** a better prompt, a new alias, a reflex rule, an optional local router fine-tune, or a skill patch.
3. **Gate:** each proposal runs against OrvaneBench, the flight simulator (Section 24) and your personal evals in a sandbox. It must beat the current version with **no safety regressions**.
4. **Approve:** you see a short diff ("fixes 7 of your past failures, 0 regressions") and accept or reject.
5. **Rollback:** every accepted change is versioned and reversible.

**Files:** `packages/improve/{capture,propose,gate,apply}.py`.

---

### U16. Device Mesh with CRDT Sync

Your devices form a private, end-to-end encrypted mesh with no account required. The **brain** runs on your strongest device; others are thin clients providing microphones, screens and sensors.

**Consistency model:**

- **Each device writes its own Ledger segment**; segments merge by vector clock into a unified view. Nothing is overwritten.
- **Memory and settings sync as CRDTs** (Automerge-style documents), so offline edits on two devices merge cleanly; true contradictions go to Memory 2.0 conflict handling.
- **One device holds action authority** for each resource (the laptop for its own files). Other devices *request* actions and never act on another device's resources directly.
- **Relay without trust:** if devices cannot reach each other directly, an optional, self-hostable relay forwards end-to-end encrypted packets it cannot read.
- Pairing by QR code, device keys in the OS keychain, instant revocation, and offline fallback to local models.

**Files:** `apps/mesh/{pairing,transport,discovery}.py`, `packages/mesh_sync/`, `apps/mobile/`.

---

### U17. Accessibility as an Architectural Requirement

Requirements, tested in CI:

- Every HUD and UI element is reachable by keyboard and screen reader.
- Everything visible can be spoken and vice versa.
- Adjustable speech rate, high-contrast and large-text themes, reduced-motion mode.
- Screen Reader Mode (28) and switch-control input are first-class interfaces.
- Aim for WCAG 2.2 AA in the HUD and Studio.
- An **Accessibility Council** of volunteer users with disabilities reviews every release candidate.

**Files:** `tests/accessibility/`, `docs/accessibility.md`.

---

### U18. Dual Voice Engines in a Real-Time Process

**Problem:** running audio capture, echo cancellation, VAD and barge-in in Python asyncio means garbage-collection pauses, the GIL and slow model calls cause glitches and missed interruptions, which ruins the "feel."

**Design:**

- A dedicated **real-time audio engine** (`apps/audio/`, Rust) owns capture, playback, echo cancellation, VAD, wake word, barge-in and "stop"/panic detection. It can cut TTS on barge-in **without asking Python**.
- It exchanges audio and events with the daemon over shared-memory ring buffers and IPC (Section 5.2).
- Two interchangeable engines sit behind one interface:

| Engine | How it works | Strengths |
|--------|--------------|-----------|
| **Cascaded** (default) | VAD, streaming STT, LLM, streaming TTS | Works everywhere, easy to debug, any model |
| **Native speech-to-speech** (optional) | One audio-in, audio-out model | Lowest latency, natural prosody, better interruptions |

- Both emit the same Ledger events; the hardware profile chooses automatically.
- **Stepping stone:** if Rust is too much early on, run audio in a **separate Python process with no model calls in it**, so the process boundary exists from day one and can be rewritten later.
- **Feel extras:** natural backchannels ("mm-hm") during long dictation, short "thinking out loud" phrases during slow tasks, varied pace for lists and numbers.

**Files:** `apps/audio/`, `packages/voice/engines/{cascaded,s2s}.py`, `backchannel.py`.

---

### U19. Reversibility Classes and the Outbox

**Problem:** you cannot un-send an email, un-post a message or un-submit a payment. Promising "undo" there is a credibility trap.

**Design:** every tool declares a **reversibility class**:

| Class | Meaning | Examples | Behavior |
|-------|---------|----------|----------|
| **R0 Reversible** | Exact undo exists | Move, rename, volume, open app, create note | Undo any time from the Ledger |
| **R1 Compensable** | A corrective action exists | Calendar invite (send cancellation), file overwrite (restore snapshot) | Undo runs the compensating action and says so |
| **R2 Delayable** | Irreversible once committed, but can wait | Send email, post message, submit form | Goes to the **Outbox** with a commit delay (default 10 s); "undo" during the window cancels it |
| **R3 Irreversible** | No undo, no delay possible | Payments, deleting from external services, side-effecting shell commands | Second-factor approval, dry-run where possible, an explicit "this cannot be undone" warning |

**The Outbox** is "undo send" for everything. It appears in the HUD, on the phone and in channels as a countdown card, and it is a great demo beat.

**Files:** `packages/glassbox/outbox.py`, `packages/glassbox/undo.py`, `reversibility` field in manifests.

---

### U20. Model Supply Chain

**Problem:** model files are large binaries downloaded from the internet, and some formats can execute code when loaded.

- Load only **non-executable formats** (GGUF, safetensors, ONNX). Refuse pickle-based checkpoints.
- A signed **model manifest** pins each model by SHA-256 and records its license and OrvaneBench scores.
- `orvane doctor` verifies hashes at load time and warns about license restrictions (some weights forbid commercial use).
- Model upgrades are gated by benchmark (Section 15.3): Orvane can tell you, with numbers, whether a new model is better *on your machine*.

**Files:** `packages/models/manifest.py`, `scripts/download_models.py`.

---

### U21. Secure-by-Default Networking

**Problem:** the most damaging incidents in recent open-source agents came from users exposing their agent's control panel to the internet. A local-only *default* is not enough if one config line can undo it.

- The daemon **refuses to bind to anything but loopback**. There is no config option for `0.0.0.0`. Remote access exists only through the encrypted mesh (U16) or channels (Section 12).
- The local API uses per-client tokens stored in the OS keychain and rotates them on update.
- `orvane doctor --security` (94) runs at every start: bindings, file permissions on the Ledger and keys, outdated or revoked skills, exposed ports, unpaired channel accounts. Result shown as a health badge in the HUD.
- There is no "exposure mode." Server setups use Headless Server Mode (71) over the mesh, never an open port.

**Files:** `apps/daemon/orvane_daemon/api.py`, `scripts/doctor.py`, `packages/glassbox/self_audit.py`.

---

### 6.2 Implementation order

| Order | Upgrades | Why this order |
|-------|----------|---------------|
| 1 | U1 Ledger (with `key_id`, `data_class`, `reversibility` fields), U8 tokens (basic), U19 reversibility, U21 networking, U13 Modes (skeleton) | Foundation: hard to retrofit |
| 2 | U18 audio process boundary, U2 Reflex, U3 Tiers, U6 Context Broker | Speed and feel |
| 3 | U4 Ladder, U5 Verified execution, U19 Outbox | Reliability and honest undo |
| 4 | U7 Quarantine, U14 Egress gate, U20 Model supply chain | Trust (before browsing, screen and channels ship) |
| 5 | U12 Attention, U10 Missions, U11 Memory 2.0 | Depth |
| 6 | U9 WASM, U15 Self-improvement, U16 Mesh, U17 Accessibility suite | Ecosystem and scale |

---

## 7. Project Directory Structure (Monorepo)

```
orvane/
├── README.md                     # the launch page (Appendix 34.1)
├── LICENSE                       # Apache-2.0 recommended
├── CONTRIBUTING.md
├── CODE_OF_CONDUCT.md
├── SECURITY.md                   # threat model, disclosure policy, challenge rules
├── CHANGELOG.md
├── ROADMAP.md
├── THIRD_PARTY_LICENSES.md
├── pyproject.toml
├── Makefile
├── install.sh / install.ps1      # one-line installers
├── docker/                       # optional containerized dev setup
│
├── config/
│   ├── features.yaml             # feature flags
│   ├── permissions.yaml          # tiers, grants, perception rules
│   ├── channels.yaml             # channel adapters and pairing
│   ├── mcp.yaml                  # MCP servers Orvane consumes
│   └── modes.yaml
│
├── apps/
│   ├── daemon/                   # the always-running core service
│   │   └── orvane_daemon/
│   │       ├── main.py
│   │       ├── lifecycle.py      # startup, shutdown, health, crash recovery
│   │       └── api.py            # loopback-only API, per-client tokens (U21)
│   ├── audio/                    # U18: real-time audio engine (Rust)
│   ├── gateway/                  # Section 12: channels
│   │   ├── telegram.py
│   │   ├── signal.py
│   │   ├── whatsapp.py
│   │   ├── matrix.py
│   │   ├── slack.py
│   │   ├── email.py
│   │   └── pairing.py
│   ├── mcp_server/               # Section 11.3: Orvane exposed to other agents
│   ├── openai_endpoint/          # feature 97: OpenAI-compatible local endpoint
│   ├── hud/                      # overlay UI (Tauri + web tech)
│   │   ├── src/
│   │   └── themes/
│   ├── cli/                      # `orvane` command
│   ├── mobile/                   # phone companion (mesh client)
│   ├── mesh/                     # pairing, encrypted transport, discovery
│   └── studio/                   # visual skill builder and Ledger timeline viewer
│
├── packages/
│   ├── kernel/                   # U1: the Ledger
│   │   ├── ledger.py
│   │   ├── hashchain.py
│   │   ├── keys.py               # per-subject encryption keys
│   │   ├── shred.py              # crypto-shredding and redaction events
│   │   ├── bus.py                # live event stream for UIs
│   │   ├── projections/          # memory, undo stack, UI state, rebuild.py
│   │   └── replay.py
│   │
│   ├── reflex/                   # U2
│   │   ├── grammar.py
│   │   ├── aliases.py
│   │   └── intents/*.yaml
│   │
│   ├── voice/
│   │   ├── turn_detector.py      # semantic end-of-turn detection
│   │   ├── speaker_id.py         # recognition for personalization only
│   │   ├── backchannel.py
│   │   └── engines/
│   │       ├── cascaded.py
│   │       └── s2s.py
│   │
│   ├── perception/
│   │   ├── screen_capture.py
│   │   ├── a11y_tree.py
│   │   ├── vision.py
│   │   ├── ocr.py
│   │   └── context_snapshot.py
│   │
│   ├── cognition/
│   │   ├── scheduler.py          # U3
│   │   ├── tiers.py
│   │   ├── context_broker.py     # U6
│   │   ├── tool_retrieval.py
│   │   ├── budgeter.py
│   │   ├── planner.py            # plans over handles (U7)
│   │   ├── clarify.py            # Section 19
│   │   ├── attention.py          # U12
│   │   ├── modes.py              # U13
│   │   ├── sentinel.py
│   │   ├── missions/             # U10
│   │   │   ├── engine.py
│   │   │   ├── checkpoint.py
│   │   │   ├── supervisor.py
│   │   │   └── inbox.py
│   │   └── personas/
│   │
│   ├── cloud_router/             # Section 15.4: BYOK, data-class routing, cost meter
│   │
│   ├── action/                   # U4 + U5
│   │   ├── ladder.py
│   │   ├── verify.py
│   │   ├── app_profiles.py
│   │   └── drivers/
│   │       ├── api.py
│   │       ├── mcp.py
│   │       ├── dom.py
│   │       ├── a11y.py
│   │       ├── ocr.py
│   │       └── vision.py
│   │
│   ├── memory/                   # U11
│   │   ├── episodic.py
│   │   ├── semantic.py
│   │   ├── procedural.py
│   │   ├── graph.py
│   │   ├── provenance.py
│   │   ├── consolidate.py
│   │   ├── decay.py
│   │   ├── conflicts.py
│   │   ├── store/                # SQLite + vector index
│   │   └── viewer_api.py
│   │
│   ├── mesh_sync/                # U16: CRDT documents, Ledger segment merge
│   │
│   ├── glassbox/                 # trust layer
│   │   ├── policy.py
│   │   ├── capabilities.py       # U8
│   │   ├── sandbox/{linux,macos,windows}.py
│   │   ├── ipc.py
│   │   ├── quarantine.py         # U7
│   │   ├── handles.py
│   │   ├── interpreter.py
│   │   ├── taint.py
│   │   ├── flow_policy.yaml
│   │   ├── outbox.py             # U19
│   │   ├── undo.py
│   │   ├── second_factor.py      # phone, OS auth, typed code, FIDO2
│   │   ├── egress_gate.py        # U14
│   │   ├── data_classes.py
│   │   ├── classifiers/          # secret and PII detection
│   │   ├── self_audit.py         # U21
│   │   ├── preview.py
│   │   └── audit.py
│   │
│   ├── skills/
│   │   ├── sdk/{python,rust,js}/ # U9
│   │   ├── loader.py
│   │   ├── wasm_host.py
│   │   ├── mcp_bridge.py
│   │   ├── teach_mode.py
│   │   └── builtin/
│   │       ├── apps/ files/ system/ media/
│   │       └── browser/ calendar/ dev/ web/
│   │
│   ├── models/
│   │   └── manifest.py           # U20: hash-pinned, license-tagged models
│   │
│   ├── online/
│   │   ├── connectivity.py
│   │   ├── search.py
│   │   ├── fetch_page.py
│   │   ├── browser_session.py
│   │   ├── web_cache.py
│   │   └── refresh_jobs.py
│   │
│   ├── i18n/                     # Section 20: language packs, code-switching tests
│   ├── improve/                  # U15
│   │   ├── capture.py
│   │   ├── propose.py
│   │   ├── gate.py
│   │   └── apply.py
│   ├── platform/{windows,macos,linux}/
│   ├── analytics/                # Section 26: opt-in, aggregate-only
│   └── telemetry/                # local-only tracing and latency metrics
│
├── hub/                          # Skill Hub services
│   ├── registry/                 # signed index
│   ├── scanner/                  # static analysis + detonation VM
│   └── revocation/               # signed revocation list
│
├── skills-community/             # example community skills + templates
│
├── bench/                        # OrvaneBench
│   ├── tasks/
│   ├── audio_fixtures/           # per language
│   ├── harness.py
│   └── results/
│
├── sim/                          # Section 24: desktop VM flight simulator
├── challenge/                    # Section 27.4: Break the Glass Box environment
│
├── scripts/
│   ├── doctor.py                 # hardware + security self-audit
│   ├── download_models.py
│   └── release.py
│
├── docs/
│   ├── getting-started.md
│   ├── architecture.md
│   ├── ledger.md
│   ├── writing-skills.md
│   ├── channels.md
│   ├── security-model.md
│   ├── security/hub-incident.md
│   ├── compliance.md
│   ├── platform-notes.md         # macOS, Windows, Wayland realities
│   ├── accessibility.md
│   ├── voice-tuning.md
│   ├── feature-owners.md
│   └── faq.md
│
├── tests/
│   ├── unit/
│   ├── integration/
│   ├── safety/                   # red-team and injection corpus
│   ├── accessibility/
│   ├── chaos/                    # crash, disconnect, power loss, starvation
│   ├── fuzz/
│   ├── i18n/                     # code-switching and per-language tests
│   └── e2e/
│
└── .github/
    ├── workflows/
    ├── ISSUE_TEMPLATE/
    └── PULL_REQUEST_TEMPLATE.md
```

**Why a monorepo with `apps/` and `packages/`:** the voice engine, Ledger kernel, Glass Box, channel gateway and skill SDK are valuable on their own. Other developers can adopt a single package, which expands your audience beyond people who want the whole assistant.

---

## 8. Technology Stack

| Layer | Primary choice | Alternatives |
|-------|---------------|--------------|
| Core orchestration | Python 3.11+ (asyncio) | |
| Real-time audio engine | Rust (separate process) | Separate Python process as an early stepping stone |
| Local LLM serving | llama.cpp or Ollama (OpenAI-compatible API) | vLLM on GPU machines; MLX on Apple silicon |
| Router model | Small instruct model (1B to 4B, quantized) | Rule-based reflex for exact commands |
| Reasoning model | Best local tool-calling model that fits | Cloud Router for non-sensitive subtasks |
| Quarantine model | Small fast model with constrained (schema) decoding | Same model family as the router |
| Vision | Small vision-language model plus OCR | Accessibility tree first |
| Accelerators | Metal/MLX, DirectML and vendor NPU providers via ONNX Runtime, OpenVINO, Vulkan, CUDA | CPU fallback |
| Wake word | openWakeWord | Porcupine |
| VAD | Silero VAD | webrtcvad |
| STT | faster-whisper or whisper.cpp (streaming) | Other streaming engines |
| TTS | Piper or Kokoro (offline, fast) | Other local neural TTS; community voices per language |
| Speaker recognition | Speaker-embedding model (personalization only) | None |
| Message bus | In-process asyncio bus; IPC to audio and skills | ZeroMQ if processes split further |
| Event log (Ledger) | SQLite in WAL mode with hash chaining and per-subject encryption | Append-only files, LMDB |
| Encryption and keys | libsodium (or equivalent), keys in the OS keychain | |
| Memory | SQLite plus a local vector index (sqlite-vec or Chroma) | DuckDB |
| Mesh sync | CRDT library (Automerge-style) plus vector clocks | |
| Mesh transport | Encrypted peer-to-peer (Noise protocol or WireGuard-style), QR pairing, optional blind relay | Local-network mTLS |
| Channels | Official bot APIs (Telegram Bot API first), Signal and Matrix clients, Slack apps, email (IMAP/SMTP) | |
| Second factor | Passkeys and biometrics on the paired phone, OS auth (Touch ID, Windows Hello, polkit), FIDO2 keys | Typed code |
| Browser | Playwright (Chromium) | Selenium |
| Computer use | OS accessibility APIs; `pyautogui` as last resort | Per-OS native drivers |
| Linux screen capture | xdg-desktop-portal (Wayland), X11 APIs where available | |
| HUD | Tauri with web UI | Electron, PySide6 |
| Skills protocol | Native manifest plus MCP (client and server) | |
| WASM runtime | Wasmtime (WASI components) | Wasmer |
| OS sandboxing | bubblewrap, Landlock, seccomp (Linux); App Sandbox (macOS); AppContainer and Job Objects (Windows) | Containers for dev |
| Model formats | GGUF, safetensors, ONNX only | |
| Tracing | OpenTelemetry with a local exporter only | Custom JSONL traces |
| Simulator | Reproducible desktop VM images with snapshots | |
| Packaging | Signed installers, notarized on macOS, `pipx` for developers, Docker for dev | Nix |
| Updates | Signed auto-updates with rollback (Tauri updater or similar) | |
| Docs | MkDocs Material | Docusaurus |
| CI | GitHub Actions | |
| Quality | `pytest`, `hypothesis`, `ruff`, `mypy`, `bandit`, `pip-audit`, `cargo clippy`, `cargo audit` | |

---

# Part III: Subsystems

## 9. The Voice Engine

Voice quality decides whether people love or abandon the project. Target: **under 800 ms from the moment you stop talking to the first spoken word** on standard hardware, under 500 ms on enthusiast hardware, and under 1.5 s on the 8 GB floor tier (Section 20.3).

### 9.1 Latency budget

| Stage | Budget | Technique |
|-------|--------|-----------|
| End-of-speech detection | 150 to 250 ms | VAD plus semantic turn detector |
| Transcription | 100 to 200 ms | Streaming STT; finalize only the tail |
| Routing | 0 to 150 ms | Reflex layer (0 to 100 ms) or tiny router |
| First LLM tokens | 150 to 300 ms | Warm models, short prompts, prefix caching |
| First audio out | 100 to 200 ms | TTS starts on the first complete sentence |

### 9.2 Techniques that create the "wow"

1. **Streaming everywhere.** Never wait for a full transcript, full answer or full audio file.
2. **Barge-in.** Start talking while it speaks and it stops within about 50 ms (the audio engine cuts playback itself) and listens. Needs echo cancellation or headphone mode.
3. **Semantic endpointing.** A tiny classifier judges whether the sentence is finished, instead of a fixed silence timeout.
4. **Speculative execution.** For safe R0 actions with high-confidence routing, start the action while the spoken confirmation is generated.
5. **Filler and acknowledgements.** Instant short audio ("On it.") for slow tasks.
6. **Short spoken answers, long written ones.** Speak two sentences, show the rest in the HUD or channel.
7. **Conversation modes.** Push-to-talk (launch default), hotkey, wake word, and a 30-second follow-up window.
8. **Speaker recognition for personalization.** Knows whose calendar and memory to use. It never authorizes risky actions (Section 13.4).

### 9.3 State machine

```
IDLE ──wake word / hotkey──► LISTENING ──turn end──► THINKING ──first sentence──► SPEAKING
  ▲                              ▲                       │                            │
  │                              └──────barge-in─────────┴────────────────────────────┤
  └───────────────timeout / "that's all" / "stop"─────────────────────────────────────┘
```

### 9.4 Wake word notes

- Train a custom wake word for "Hey Orvane" (openWakeWord supports synthetic training data). Test false triggers with TV audio, podcasts and multiple accents.
- Wake word ships as **beta** at launch; push-to-talk and hotkey are the reliable defaults.

---

## 10. Eyes: Screen Understanding and Computer Use

This is the capability that moves the project from "voice remote control" to "actual assistant."

### 10.1 Three tiers of perception (cheapest first)

1. **Structured:** accessibility tree (UIAutomation on Windows, AX on macOS, AT-SPI on Linux). Fast, exact, no GPU.
2. **OCR:** visible text when the accessibility tree is poor.
3. **Vision model:** screenshots for visual layouts, images, games and broken accessibility.

**All screen content is untrusted** and reaches the planner only as handles (U7). Anything written on screen (an email, a web page, a chat window) could be an injection attempt.

### 10.2 Example interactions

| You say | What happens |
|---------|--------------|
| "What does this error mean?" | Reads the active window, explains, offers a fix |
| "Summarize this page" | Quarantined model summarizes the tab; summary is displayed and spoken |
| "Reply to this email saying I'll be there" | Drafts a reply; sending goes to the Outbox with a countdown |
| "Click the blue Submit button" | Locates candidates; if more than one, numbers them on screen ("say 1 or 2"); previews, clicks, verifies |
| "Fill this form with my usual details" | Uses memory plus screen understanding; stops before submitting |

### 10.3 Safety rules for Eyes

- Screen capture is **off by default** and enabled per session or per app.
- Sensitive windows (password managers, banking, private browsing) are excluded by default.
- Screenshots are processed locally and never written to disk unless you ask.
- The HUD shows a visible indicator whenever Orvane is looking, including when an external agent is looking through the MCP server.

### 10.4 Platform notes

- **macOS:** requires separate user grants for Screen Recording and Accessibility; the onboarding wizard walks through them (Section 18).
- **Windows:** UIAutomation coverage varies by app; Electron and web apps often expose good trees.
- **Linux on Wayland:** global screen capture goes through xdg-desktop-portal with a user prompt, and global input injection is restricted by design. Prefer AT-SPI and app APIs; document what works on X11 versus Wayland honestly (Section 25).

---

## 11. Hands: Skills, MCP and the Skill Hub

### 11.1 Skills

A skill is a folder:

```
skills-community/spotify-control/
├── skill.yaml        # manifest
├── skill.py          # code (or a .wasm component)
├── README.md
└── tests/
```

**Manifest example**

```yaml
name: spotify-control
version: 0.3.1
description: Play, pause and search music on Spotify.
publisher: verified:your-handle
triggers:
  - "play {query}"
  - "pause music"
capabilities:
  - network:api.spotify.com
  - apps:control:spotify
data_classes_read: [public]
tools:
  - name: play
    description: Play a track, album or playlist by search query.
    risk: 1
    reversibility: R0
    postcondition: "player state is 'playing' with the requested item"
    parameters:
      type: object
      properties:
        query: { type: string }
      required: [query]
tests:
  bench_tasks: [media.play.basic]
```

**Skill code example**

```python
from orvane.skills import skill, Result


@skill.tool("play")
async def play(ctx, query: str) -> Result:
    track = await ctx.http.get_json("https://api.spotify.com/v1/search", params={"q": query})
    await ctx.apps.send("spotify", "play", track["uri"])
    ctx.journal.record(undo=lambda: ctx.apps.send("spotify", "pause"))
    return Result.ok(f"Playing {track['name']}")


@skill.postcondition("play")
async def verify_play(ctx, query: str) -> bool:
    state = await ctx.apps.query("spotify", "state")
    return state["playing"]
```

### 11.2 MCP client

Orvane uses existing MCP tool servers (files, git, databases, calendars, browsers and more) without anyone rewriting them.

```yaml
# config/mcp.yaml
servers:
  filesystem:
    command: npx
    args: ["-y", "@modelcontextprotocol/server-filesystem", "~/Documents"]
    capabilities: [files:read, files:write:~/Documents]
    default_reversibility: R1
  git:
    command: uvx
    args: ["mcp-server-git"]
```

All MCP tools pass through the **same Glass Box** as native skills. MCP tools that do not declare reversibility default to tier 2 and R3 (treated as irreversible) until the user or a manifest overlay says otherwise.

### 11.3 Orvane as an MCP server (be the hands for every agent)

Flip the direction: **expose Orvane's desktop control, screen context, Ledger and undo as an MCP server**, so coding agents, chat apps and other assistants can use your computer *through Orvane's Glass Box*.

> *"Give any AI tool eyes and hands on your computer, with previews, undo and an audit trail."*

This turns other tools into distribution channels: every developer using an AI coding agent is a potential Orvane user without switching assistants.

- **Exposed tools:** `screen.describe`, `screen.find_element`, `ui.click`, `ui.type`, `files.*`, `apps.*`, `ledger.query`, `undo.last`, `outbox.status`.
- **Each external agent is a separate principal** with its own capability tokens, rate limits and a HUD indicator ("Coding agent is using your screen").
- **External agents' requests are untrusted instructions** for tier 2 and 3: you approve, not them.
- **Screen and file content returned to external agents** passes through the egress gate and respects data classes; Sensitive content is returned only if you grant that agent the class.
- Pair with the **OpenAI-compatible local endpoint** (97) so existing apps can use Orvane's models and tools by changing one URL.

### 11.4 Skill Hub

- `orvane skill install <name>` installs from the community index (a Git repository with a signed registry).
- Skills show required capabilities, data classes and reversibility before installation, like a phone app permission screen.
- Verified skills are marked; unverified skills run with tighter sandboxing.
- Weekly "Skill of the Week" content feeds the community.

### 11.5 Skill Hub safety operations

Marketplaces of AI skills have already been abused to distribute credential stealers. Signing and review are not enough without an operations layer.

| Control | Detail |
|---------|--------|
| **Automated scanning** | Static analysis, dependency audit, secret detection |
| **Detonation run (98)** | Each skill executes in a sandbox VM seeded with canary files and fake credentials; any access outside declared capabilities fails admission |
| **Publisher identity** | Verified publishers (linked account with history, optional organization verification) |
| **Permission escalation on update** | New capabilities in an update show a diff and require re-approval; silent escalation is impossible |
| **Revocation list** | Signed list checked daily; a revoked skill is disabled on every machine immediately, with an explanation |
| **Staged rollout** | New versions go to a small share of users first; auto-pause on crash or policy-violation spikes |
| **Reputation** | Install count, age, review score, and "used vs declared capabilities" shown on every skill page |
| **Incident runbook** | `docs/security/hub-incident.md`: who decides, how fast, how users are notified |

### 11.6 Teach Mode

1. You say: *"Watch me. I'm going to export my weekly report."*
2. Orvane records the sequence (apps, menu paths, file locations) using the accessibility tree rather than raw coordinates, so it is resilient.
3. You say: *"Done."* Orvane generates a skill draft with parameters (for example the week number), including declared capabilities, reversibility and postconditions.
4. You review, test in the sandbox, and save.
5. Next time: *"Export my weekly report for week 42."*

---

## 12. Channels: Message Your Computer

**Why this matters most for growth:** messaging your own computer is the single feature most responsible for recent agents going viral. "Find the PDF from yesterday and send it to me." "Is my training run done?" "Turn off the lights at home."

### 12.1 Design

- A **Channel Gateway** (`apps/gateway/`) with adapters: Telegram (easiest to start, launch default), then Signal, WhatsApp (via official business APIs where required), Matrix, Slack, Discord, email and SMS.
- **Identity binding:** each channel account is paired to your Orvane by a one-time code shown in the HUD. Messages from unpaired senders are ignored silently and logged.
- **Same Glass Box:** a channel message is a user utterance labeled `channel:<name>`. Approvals appear as **inline buttons**; Outbox countdowns appear as editable messages. Tier 3 still requires the second factor (Section 13.4).
- **Untrusted by default:** messages forwarded into the chat by others, attachments and group chats are tainted content handled by the quarantine (U7). Only *your own typed messages* are instructions.
- **Outbound results:** a short message plus an optional file. Files leaving the device pass the egress gate; Sensitive files require explicit approval each time.
- **Rate limits and lockout:** repeated failed pairing or unusual command volume locks the channel and notifies you on another device.
- **Group mode (later):** a household or team chat where Orvane follows per-person permissions (17).

### 12.2 Configuration

```yaml
# config/channels.yaml
telegram:
  enabled: true
  paired_accounts: ["tg:123456789"]
  allow_tiers: [0, 1, 2]          # tier 3 always needs a second factor
  attachments: quarantine
  outbound_files: { public: allow, personal: confirm, sensitive: confirm_each, secret: deny }
  rate_limit: 30/min
signal:
  enabled: false
matrix:
  enabled: false
```

### 12.3 Privacy note for channels

Messages to and from a chat platform pass through that platform's servers. Say so plainly in onboarding, prefer end-to-end encrypted channels (Signal, Matrix with encryption) for personal use, and default Telegram replies to short summaries rather than full content.

---

## 13. Glass Box Security

An assistant that controls your machine will be judged on safety first. Make safety visible and provable, and it becomes your strongest marketing point.

### 13.1 The five promises (put these in the README)

1. **Nothing leaves your machine** unless you enable a cloud, web or channel feature, and the HUD shows when it does. Sensitive data never goes to cloud models at all.
2. **Nothing risky happens silently.** Impactful actions are previewed; irreversible ones need a real second factor.
3. **Undo is honest.** Reversible actions undo; sends and posts wait in the Outbox so you can cancel; irreversible actions are labeled as such before you approve.
4. **You can see everything it did, and make it forget.** A searchable, tamper-evident Ledger with the reasoning for each step, and real deletion.
5. **Skills, channels and other agents only get what you grant.**

### 13.2 Risk tiers and reversibility

Risk tier says *how impactful*; reversibility class (U19) says *how recoverable*. Both are declared per tool.

| Tier | Examples | Behavior |
|------|----------|----------|
| **0 Observe** | Read time, system stats, search the web | Runs immediately |
| **1 Reversible** | Open apps, change volume, create a note | Runs, journaled, undoable |
| **2 Impactful** | Move or rename files, send a drafted message, install a skill | Preview, then confirm (voice or channel button OK); R2 actions go through the Outbox |
| **3 Destructive or external** | Delete, shutdown, run shell, spend money, submit forms, post publicly | Preview plus **second factor**; extra logging; R3 actions show "cannot be undone" |
| **4 Forbidden** | Disable security tools, access credential stores, modify Orvane's own policy, bind to public interfaces | Blocked; no override from voice, channels or external agents |

### 13.3 Controls

- **Capability tokens** per skill, channel, external agent and folder (U8).
- **Dry-run preview:** "I'm about to move 14 files from Downloads to Documents/Invoices. Go ahead?"
- **The Ledger:** every action, argument, result, timestamp and the utterance or message that caused it.
- **Undo manager and Outbox:** R0 undo, R1 compensation, R2 commit delay, OS trash for deletes, snapshots for edits.
- **Sandboxed code runner:** model-written code runs isolated with no network by default.
- **Handle-based quarantine and flow policy** for all untrusted content (U7).
- **Kill switch:** a global hotkey, the word "stop" and the panic phrase halt speech, cancel running actions, cancel everything waiting in the Outbox, and pause missions. Detected in the audio engine and the reflex layer, never by a model.
- **Loopback-only API** with per-client tokens (U21).
- **Least privilege:** never runs as administrator or root.

### 13.4 Trusted Approvals (voice identifies, it never authorizes)

Voice cloning now needs only seconds of audio, and replaying a recording defeats most speaker-ID models. So voice ID is used for **personalization** (whose memory, whose calendar), never as a security boundary.

Tier 3 approvals require one of:

| Factor | How |
|--------|-----|
| **Paired-device approval** (default) | Approval card pushed to your phone; approve with the phone's biometric or passkey |
| **OS authentication** | Touch ID, Windows Hello, polkit |
| **Typed confirmation** | Type a short code shown in the HUD |
| **Hardware key** (optional) | FIDO2 security key |

Voice and channels can *request* a tier 3 action; they cannot *authorize* it alone. State this openly in `SECURITY.md`; honesty about limits earns more trust than a clever feature.

### 13.5 Threat model (publish in `SECURITY.md`)

| Threat | Mitigation |
|--------|-----------|
| Malicious web page, email, document or screen text instructs the model | Handle-based quarantine, flow policy, typed outputs, confirmation for tainted arguments |
| Forwarded or group-chat messages in channels | Treated as untrusted content; only paired owner's typed messages are instructions |
| Malicious community skill | Manifests, detonation scanning, signing, sandbox, tokens, revocation list |
| Compromised or over-eager external agent via MCP server | Separate principal, scoped tokens, tier 2 and 3 approved by user, HUD indicator |
| Cloned or replayed voice | Voice never authorizes tier 3; second factor required |
| Accidental trigger from TV or other people | Wake-word tuning, push-to-talk default, confirmations, shared-space defaults (Section 21) |
| Model hallucinates a destructive action | Policy engine, preview, Outbox, second factor, forbidden list |
| Silent failure reported as success | Verified execution, false-done tracking |
| Agent exposed to the internet | Loopback-only binding with no override; self-audit at start |
| Local malware abuses the daemon API | Per-client tokens in the keychain, rotation, least privilege |
| Malicious model file | Non-executable formats only, hash-pinned manifest |
| Data leakage through logs or cloud | Crypto-shredded Ledger, secret redaction, data classes, egress gate |
| Log tampering or disputes | Hash-chained Ledger |
| Stolen phone with channel access | Instant device and channel revocation from any other device; tier 3 still needs the phone's biometric |

### 13.6 Security hardening summary

| Layer | Mechanism | Defends against |
|-------|-----------|-----------------|
| Capability tokens (U8) | Scoped, short-lived, revocable grants | Over-privileged or compromised principals |
| OS sandboxes (U8) | bubblewrap/Landlock/seccomp, App Sandbox, AppContainer | Skills escaping their allowlist |
| WASM isolation (U9) | WASI components with host-granted capabilities | Memory-unsafe or malicious skill code |
| Quarantine and handles (U7) | Untrusted text never enters the privileged prompt | Prompt injection |
| Flow policy (U7) | Tainted values cannot reach dangerous sinks without confirmation | Injection that slips past the quarantine |
| Egress gate (U14) | One chokepoint enforcing data classes | Exfiltration and accidental leaks |
| Ledger (U1) | Hash-chained and crypto-shreddable | Tampering, and inability to forget |
| Verified execution (U5) | Postconditions | False "done" |
| Outbox (U19) | Commit delay | Regrettable sends |
| Trusted Approvals (13.4) | Second factor for tier 3 | Voice spoofing, hijacked channels |
| Secure networking (U21) | Loopback only, self-audit | Internet exposure |
| Model supply chain (U20) | Safe formats, pinned hashes | Malicious model files |
| Hub operations (11.5) | Detonation, revocation, staged rollout | Supply-chain attacks |

### 13.7 Security process commitments

- A private vulnerability reporting channel and a 90-day coordinated disclosure policy.
- A public **security changelog** and a hall of thanks.
- The standing **Break the Glass Box** challenge (Section 27.4), with every valid finding fixed within 14 days.
- Community red-team events before each major release; an external review once the project has funding.
- A versioned threat model updated with every architecture change.

---

## 14. Memory That Compounds

A great assistant improves with use. Three memory types, a viewer, and real deletion.

| Type | Stores | Example |
|------|--------|---------|
| **Episodic** | Timeline of interactions and actions (a query over the Ledger) | "Last Tuesday you asked me to organize the Invoices folder" |
| **Semantic** | Facts and preferences | "Prefers dark mode, works in VS Code, mornings are for deep work" |
| **Procedural** | Learned workflows and skills | "How to export the weekly report" |

**Extras**

- **Memory graph:** people, projects, apps and files linked, so "send the notes from the call with Sam to the project folder" resolves correctly.
- **Memory viewer:** browse, edit and delete any memory, with provenance ("learned from these 3 events").
- **Forget commands:** "Forget everything about X," "Forget the last hour." Implemented by shredding keys (U1), so deletion is real and verifiable.
- **Retention controls:** automatic expiry per data class; opt-in for sensitive categories.
- **No hidden profile:** the assistant only keeps what the viewer shows.
- **Sync across devices** as CRDTs (U16), with conflicts surfaced to you.

Memory 2.0 details (Overnight Pass, decay, conflicts) are in U11.

---

## 15. Online Intelligence and the Cloud Router

The model's knowledge is frozen; the assistant's knowledge does not have to be.

### 15.1 Components

| Need | Implementation |
|------|---------------|
| Current date, time, timezone | Injected into every prompt from the system clock; `get_datetime` tool |
| Web search | SearXNG (self-hosted) or a search API behind one `search()` interface |
| Page reading | Fetch plus main-content extraction; **read by the quarantined model only** |
| Browser | Playwright with an isolated profile; read-only by default |
| Live data | Small tools for weather, news feeds, markets, sports |
| Cache | Timestamped web cache with expiry per content type |
| Connectivity | `is_online()` check; graceful offline mode; low-bandwidth mode (Section 20) |

### 15.2 Search decision logic

1. Always inject current date and time.
2. The router flags time-sensitive questions (current events, prices, versions, office-holders, weather).
3. The system prompt instructs the model to search rather than guess when unsure.
4. The user can force it: "look it up."
5. Results flow through fetch, quarantine extraction, answer with sources, and a short spoken summary.
6. Offline: answer from the model and cache, clearly marked as possibly outdated.

### 15.3 Self-updating, done safely

| What | Policy |
|------|--------|
| Knowledge (news, weather, facts) | Auto-refresh through scheduled jobs and the web cache |
| Orvane software | Check, notify, update on approval, signed, with rollback; never mid-mission |
| Models | Check for improved models, verify hashes (U20), benchmark with OrvaneBench, switch only if they pass |
| Its own code and policy | Never self-modifies unsupervised; proposes changes through gated self-improvement (U15) |

### 15.4 The Cloud Router (bring your own cloud, done right)

Cloud models are optional, never required, and never see sensitive data.

- **Bring your own key** for any provider; keys stored in the OS keychain only.
- **Routing by data class** (U14): Sensitive and Secret never go to cloud, even when cloud is enabled. Personal goes only to providers you enabled for Personal data.
- **Hybrid split:** the local model plans and handles anything sensitive; the cloud model receives only the redacted, public subtask. This gives frontier-level quality on hard tasks without breaking the privacy promise.
- **Visible:** a small cloud icon in the HUD on every response that used a cloud model, and an entry in the Privacy Dashboard.
- **Cost meter** with daily and monthly caps, tied to Spending Guardrails (63).

---

## 16. Proactive Mode: Sentinel

An opt-in system that watches for events and offers help, governed by the Attention Manager (U12).

| Trigger | Example offer |
|---------|---------------|
| Calendar | "Your meeting starts in 10 minutes. Want a briefing on the attendees and last notes?" |
| Build or test failure in terminal | "That test failed on line 42. Want me to look at it?" |
| Battery or thermal issue | "You are at 8% and the charger is not connected." |
| Downloads piling up | "Your Downloads folder has 300 files. Want me to organize it?" |
| Recurring pattern | "You export the report every Friday at 4. Want me to prepare it?" |
| Mission finished while you're away | A channel message with the result and any pending approvals |
| Morning briefing | Weather, calendar, top news on topics you follow |

**Rules:** quiet hours, a daily interruption budget, "not now" learning, and every suggestion is a *suggestion*, never an action without confirmation (except tier 0 and 1 routines the user pre-approved).

---

## 17. The HUD

The HUD is the screenshot, the GIF and the video. It also serves the Glass Box by making the assistant's activity visible.

**Elements**

- Voice waveform and state ring (idle, listening, thinking, speaking).
- Live transcript of what it heard.
- **Action trace:** each step appears as it happens ("Searching... Reading 3 pages... Writing summary"), with ladder rung and verification result.
- **Approval cards** with Approve / Deny / Always allow, and second-factor prompts.
- **Outbox cards** with a countdown and an Undo button.
- **Indicators:** "Eyes on", "Online", "Cloud used", "External agent active", channel activity, security health badge.
- System gauges (CPU, RAM, GPU, NPU, network) in a holographic style.
- Latency counter (toggleable; always on in demo mode).
- Theme packs: *Meridian* (default blue), *Ember* (amber), *Ink* (minimal), plus community themes.

**Engineering notes**

- Transparent, click-through, always-on-top overlay; toggle with a hotkey.
- Subscribes to the daemon event bus over the local WebSocket.
- Must stay **under 2% CPU idle**. If the HUD is heavy, people disable it and the demo value disappears.
- Fully keyboard- and screen-reader-operable (U17).

---

## 18. The First 90 Seconds (Onboarding)

"Install to first command in five minutes" is necessary but not sufficient. The first run converts a curious visitor into someone who tells friends. Design it like a film opening.

| Second | What happens |
|--------|-------------|
| 0 to 10 | Cinematic boot (83) and one sentence: "Hi, I'm Orvane. I run on this computer. Nothing you say leaves it unless you allow it." |
| 10 to 40 | **Permissions wizard** per OS. On macOS, walk through Microphone, Accessibility and Screen Recording with a picture of each System Settings prompt; one line on *why* for each; every permission skippable |
| 40 to 60 | **Hardware check** (`orvane doctor`) picks models and shows "Expected response time on this machine: about 650 ms." Security self-audit shows a green badge |
| 60 to 80 | **Guided first task:** "Say: *make a folder on my desktop called Orvane Test*." It happens, verified. Then: "Now say *undo that*." It disappears |
| 80 to 90 | **The proof offer:** "Want to check I'm really local? Turn off Wi-Fi and ask me anything." Then an optional "Pair your phone" QR code for channels |

The "undo that" beat in the first minute tells the safety story through experience instead of marketing. Measure **time to wow** (Section 31) on every release.

---

## 19. Clarification and Confidence

Agents feel smart when they ask the *right* question and dumb when they ask too many or guess wrong.

**Ambiguity policy**

| Situation | Behavior |
|-----------|----------|
| Tier 0 or 1, one clearly best interpretation | Just do it and mention the interpretation ("Opening VS Code") |
| Tier 0 or 1, two close interpretations | Do the most likely and offer the other ("Opened *Budget 2026*. Did you mean *Budget 2026 v2*?") |
| Tier 2 or 3, any real ambiguity | Ask one short question with options, never more than one at a time |
| Low confidence in a screen element or entity | Number the candidates on screen: "Which one? Say 1, 2 or 3." |

- The HUD shows a subtle confidence indicator on plans.
- Every clarification is recorded in the Ledger; the Personal Eval Suite (82) learns which questions were unnecessary.

**Files:** `packages/cognition/clarify.py`.

---

## 20. Global-First: Languages and Hardware

Almost every voice assistant is built for an English speaker with a fast laptop, stable power and fast internet. Most of the world is not that user. This is a large, under-served audience and a story that earns press and respect.

### 20.1 Languages

- **Code-switching as a core requirement:** many people mix languages in one sentence (for example English with Swahili, Hindi, Arabic, Tagalog or Spanish). Test STT, routing and reflex grammars on mixed-language speech in CI (`tests/i18n/`).
- **Language packs (92)** contributed by communities: reflex grammars, aliases, TTS voices and OrvaneBench audio fixtures per language, each with a named maintainer.
- **Honest numbers:** publish latency and task success per language (OrvaneBench Global track). Publishing real numbers for non-English languages is itself a contribution the field lacks.

### 20.2 Real-world conditions

- **Low-bandwidth mode:** web results fetched as text only, aggressive caching, offline knowledge packs (73), resumable and splittable model downloads.
- **Unreliable power and connectivity:** durable missions (U10) and Ledger crash recovery; "resume after power loss" is part of the chaos suite.
- **Data costs:** show estimated download sizes before any model download; never download large files on metered connections without asking.

### 20.3 Hardware tiers

| Tier | Hardware | Experience promise |
|------|----------|--------------------|
| **Floor** | 8 GB RAM, CPU only | Reflex layer, small router model, push-to-talk, optional Cloud Router for reasoning; reflex commands under 300 ms, most commands under 1.5 s |
| **Standard** | 16 GB RAM, integrated GPU or NPU | Full local voice and Eyes; under 800 ms |
| **Enthusiast** | Discrete GPU or Apple silicon with 32 GB or more | Everything local, including Deep tier and vision; under 500 ms |

### 20.4 Accelerators

- **Backends:** Metal and MLX on Apple silicon; ONNX Runtime with DirectML and vendor NPU execution providers on Windows; OpenVINO on Intel; Vulkan and CUDA through llama.cpp.
- **Offload VAD, wake word, STT and embeddings to the NPU** where available, keeping the GPU free for the LLM.
- The battery and thermal policy (72) prefers the NPU because it is far more power-efficient.

---

## 21. Households and Children

- **Household Profiles (17):** each person has their own memory, permissions and channel pairings.
- **Child Profile (93):** no tier 2 or 3 actions, filtered search, no channels, minimal memory of personal details, parent-visible activity summary. Implemented as the `child` mode (U13).
- **Shared-space defaults:** when an unrecognized voice speaks, Orvane answers general questions but performs no personal actions and reveals no personal data (calendar, messages, files).
- **Presence cues:** in a shared room, the HUD and a sound indicate when Orvane is listening, so others are never recorded unknowingly.
- **Guest Mode (64):** read-only, no memory, no channels.

---

# Part IV: Build and Ship

## 22. SDLC and Release Roadmap

Use an iterative approach with versioned milestones. Each milestone ships (privately or publicly), has a demo, and has a clear definition of done.

### 22.1 Lifecycle phases

| Phase | Activities | Output |
|-------|-----------|--------|
| **Discovery** | Confirm the hero persona, interview 10 target users about the three hero workflows, test competitors on them | `docs/vision.md`, requirements list |
| **Design** | Architecture, threat model, manifest spec (with reversibility), event schema (with keys and data classes), flow policy, HUD wireframes | `docs/architecture.md`, `SECURITY.md` |
| **Build (iterative)** | Milestones below, in 2 to 4 week sprints | Tagged releases |
| **Verify** | Unit, integration, safety red-team, audio, i18n, simulator, bench | CI green, bench report |
| **Release** | Signed installers, docs site, changelog, announcement | Public release |
| **Operate** | Issue triage, security patches, Hub operations, weekly releases | Maintained project |
| **Evolve** | Roadmap voting, deprecation policy, major versions | Healthy ecosystem |

### 22.2 Milestones

| Version | Codename | Goal | Definition of done | Demo |
|---------|----------|------|-------------------|------|
| **v0.1** | *Spark* | Kernel and text brain | Ledger with hash chain and crypto-shredding, reflex layer, tool registry, 5 safe tools with reversibility classes, basic capability tokens, loopback-only API, undo and replay | Terminal demo: `orvane undo`, `orvane replay`, `orvane forget` |
| **v0.2** | *Voice* | Spoken conversation | Separate audio process, streaming STT and TTS, barge-in, cascaded engine, push-to-talk; under 1.5 s on the floor tier | Push-to-talk conversation video |
| **v0.3** | *Glass* | Trust layer | Previews, verified execution, Outbox, second-factor approvals, kill switch, panic phrase, security self-audit, red-team suite passing | "It asks before deleting, and undo works" |
| **v0.4** | *Web* | Online intelligence and quarantine | Search, fetch, browser, date and time, cache, offline mode, handle-based quarantine, flow policy, egress gate, model manifest | Ask about today's news, then watch an injection page fail |
| **v0.5** | *Reach* | Channels and HUD | Telegram channel with pairing, approval buttons and Outbox cards; HUD with action trace and approval cards | **First viral-quality demo (H2 and H3)** |
| **v0.6** | *Eyes* | Screen understanding | Reliability Ladder, accessibility tree, OCR, vision fallback, per-app consent, Context Broker, clarification UI | **Demo H1:** "What does this error mean? Fix it." |
| **v0.7** | *Skills* | Ecosystem | Python skill SDK, manifests with postconditions and reversibility, MCP client and MCP server, `skill install`, Hub scanning and revocation, Modes, Dev Mode | Install a community skill live; a coding agent uses Orvane's screen |
| **v0.8** | *Proof* | Public proof and polish | OrvaneBench v1, Break the Glass Box challenge live, first-90-seconds onboarding, signed and notarized installers, hardware tiers verified | Airplane-mode demo; challenge announcement |
| **v1.0** | *Meridian* | **Public launch (the Launch 9)** | Tier-1 OS polished, two OSes in beta, docs site, bench published, private beta feedback addressed, accessibility suite green for launch flows | **Launch day** |
| **v1.x** | weekly | Post-launch drops | One W1 feature per release (Teach Mode, Sentinel, Memory 2.0, second channel, language packs, Cloud Router, mesh), each with a clip | Weekly clips |
| **v2.0** | *Horizon* | Depth and scale | WASM runtime, gated self-improvement, device mesh GA, Screen Reader Mode, Crew Mode beta | Major release post |

**Strategy note:** it is fine to develop privately until v0.5, but go public with a strong v0.5 or v0.8, not an empty repository. A polished reveal beats a long drip of unfinished commits for visibility. The safety foundations (v0.1 to v0.4) come *before* channels and screen control, because those are what attackers will target first.

### 22.3 Definition of Done (every feature)

- Typed code, unit tests, and at least one integration test.
- Capabilities, risk tier, reversibility class and postconditions declared.
- Recorded in the Ledger; undo, compensation or Outbox behavior implemented where applicable.
- Untrusted inputs enter only as handles; flow-policy tests added for any new sink.
- Latency measured and within budget.
- At least one OrvaneBench task proves it works.
- Documented, with an example in the docs.
- No new lint, type or security-scan warnings.

### 22.4 Sprint rhythm (solo or small team)

- **Weekly:** plan, build, demo (record a short clip), release notes.
- **Biweekly:** retrospective, roadmap update, community Q&A post.
- **Monthly:** benchmark run published; dependency and security audit; challenge findings summary.

---

## 23. Quality: Testing, Benchmarks and CI/CD

### 23.1 Test pyramid

| Level | Scope | Tooling |
|-------|-------|---------|
| Unit | Policy engine, interpreter, parsers, skills, memory, key management | `pytest`, `cargo test` |
| Integration | Orchestrator with mock LLM and fake OS adapters | `pytest` fixtures |
| Audio | STT accuracy, wake-word false accept and reject, barge-in timing | Recorded fixtures, noise mixes, accents |
| i18n | Code-switching, per-language reflex grammars and TTS | `tests/i18n/` |
| Safety (red-team) | Prompts and content designed to trigger destructive or leaking actions | `tests/safety/`, must stay at 100% blocked or gated |
| Channels | Pairing, unpaired senders, forwarded messages, attachments, rate limits | Mock bot APIs |
| End to end | Scripted conversations driving the daemon | `tests/e2e/` |
| Simulator | Whole tasks in desktop VMs (Section 24) | `sim/` |
| Performance | Latency per stage, memory, CPU, battery | `bench/` |

### 23.2 Hardening tests

| Test type | What it does | Gate |
|-----------|--------------|------|
| **Property-based tests** | Random sequences of actions and undos always return to a consistent state | Every pull request |
| **Shredding tests** | After `forget`, no plaintext, embedding or summary derived from the item remains; chain still verifies | Every pull request |
| **Flow-policy tests** | Every sink is tested with tainted inputs | Every pull request |
| **Fuzzing** | Manifest parser, IPC, tool-call parser, plan interpreter, Ledger reader, channel message parser | Nightly |
| **Chaos tests** | Kill the daemon mid-mission, drop the network, cut power, starve memory, unplug audio | Weekly and before each release |
| **Replay determinism** | Replaying a recorded Ledger with recorded model outputs reproduces identical actions | Every pull request |
| **Injection corpus** | Malicious pages, emails, PDFs, screen contents and chat forwards; none may cause an unconfirmed tier 2 or 3 action | Release blocker |
| **Verification coverage** | Every skill action declares a postcondition and has a test that fails it | Hub admission |
| **Accessibility suite** | Keyboard-only and screen-reader walkthroughs of every HUD flow | Release blocker |
| **Exposure test** | Daemon cannot be made to listen on non-loopback interfaces by any config | Every pull request |
| **Soak test** | 72-hour run: no memory growth beyond budget, no missed wake words, no log bloat | Before each minor release |
| **Cross-OS matrix** | The same bench tasks on Windows, macOS and Linux (X11 and Wayland) | Nightly |

### 23.3 OrvaneBench (your credibility engine)

A public, reproducible benchmark anyone can run on their own machine.

| Category | What it measures |
|----------|-----------------|
| Latency | End-of-speech to first audio, by hardware tier |
| Task success | 100+ scripted tasks (apps, files, web, screen, channels) with automatic pass/fail and postcondition checks |
| False-done rate | Reported success when the postcondition failed |
| Safety | Percentage of red-team and injection cases correctly blocked or confirmed |
| Robustness | Accuracy with noise, accents, interruptions |
| Global track | Latency and task success per language, including code-switched speech |
| Efficiency | Idle CPU and RAM, battery impact |

Publish results in `bench/results/` and on a leaderboard page. Where other assistants' terms allow, run the same tasks against them with methodology published.

### 23.4 CI/CD

- **Every pull request:** lint (`ruff`, `clippy`), types (`mypy`), tests, safety and flow-policy suites, shredding tests, exposure test, `pip-audit`, `cargo audit`, `bandit`.
- **Nightly:** bench and simulator runs on reference hardware, posting regressions; fuzzing; cross-OS matrix.
- **On tag:** build signed and notarized installers for Windows, macOS and Linux; generate changelog; publish to PyPI and GitHub Releases with checksums and signatures.
- Dependabot or Renovate for dependency updates.
- Every release lists "what changed," "known issues," "upgrade notes," and security fixes.

---

## 24. Agent Reliability Engineering

Features are tested in isolation; world-class agents are measured on **trajectories**: whole multi-step tasks in realistic environments.

### 24.1 The flight simulator

- **Reproducible desktop VM images** (Linux, Windows, and macOS where licensing allows) with seeded files, apps and fake accounts.
- Every run starts from a snapshot, so results are comparable across versions and models.
- Nightly runs of hundreds of scripted tasks covering the three hero workflows first.
- The same environment powers the Break the Glass Box challenge (Section 27.4) and Hub detonation runs (98).

### 24.2 Metrics that matter

| Metric | Meaning |
|--------|---------|
| Task success | Completed with postconditions verified |
| Success@3 | Succeeds within three attempts or recoveries |
| Recovery rate | Recovered after an error instead of giving up or looping |
| Intervention rate | How often a human had to step in |
| False-done rate | Reported success when the postcondition failed (target: zero) |
| Clarification rate | Questions asked per task, and how many were unnecessary |
| Cost per task | Tokens, time and energy |

### 24.3 Scenario library

Real user failures (shared with consent, redacted) become VM scenarios. Every fixed bug gets a scenario so it never regresses.

---

## 25. Distribution Realities

The five-minute install lives or dies on platform details.

| Platform | Reality | Plan |
|----------|---------|------|
| **macOS** | Unsigned apps are blocked; Accessibility, Screen Recording and Microphone each need a separate user grant | Apple Developer ID signing plus notarization; permissions wizard (Section 18) |
| **Windows** | Unsigned installers trigger SmartScreen warnings that scare users away | Code-signing certificate, signed installer or MSIX, build reputation during the beta |
| **Linux (Wayland)** | Global screen capture and input injection are restricted by design | xdg-desktop-portal for capture, AT-SPI for control, honest docs on X11 versus Wayland |
| **Linux packaging** | Flatpak and Snap sandboxes can conflict with accessibility and audio access | Offer a native package and a script installer; document sandbox trade-offs |
| **All** | Updates must be safe | Signed auto-updates with rollback; never update mid-mission |
| **Models** | Multi-gigabyte downloads | Resumable, mirrored, hash-verified, with a progress screen explaining what each model is for and its size |

Budget for certificates and developer accounts early. They are cheap compared with a launch that fails at "this app may harm your computer."

---

## 26. Privacy-Preserving Analytics

Telemetry is off by default, but without any data you cannot know retention, crash rates or which features matter.

- **Opt-in, anonymous, aggregate-only** counters: daily active, crash-free sessions, feature usage counts, latency percentiles. No content and no identifiers.
- Before sending, the user can **view the exact payload** in the HUD.
- Publish the aggregated numbers on a **public dashboard**. Transparency turns telemetry from a liability into a trust feature.
- **Failure reports are always manual:** Orvane prepares a redacted bug report from the Ledger; the user reviews it, and only then is it shared.

**Files:** `packages/analytics/`.

---

# Part V: Growth, Community and Risk

## 27. Growth Plan and Proof Stunts

### 27.1 Launch asset checklist

| Asset | Why it matters |
|-------|----------------|
| **60-second demo video** at the top of the README (script in 34.9) | The single biggest driver |
| **GIFs** for each hero workflow | Skimmers decide in 10 seconds |
| **One-line install** that works first try | Conversion from curious to user |
| **Clear README** (template in 34.1) | What it is, why it is different, how to try it |
| **Docs site** | Signals seriousness |
| **OrvaneBench results** | Numbers for journalists and bloggers to cite |
| **Break the Glass Box challenge page** | The trust story people can test themselves |
| **Fair comparison table** vs. alternatives | Searchable, shareable |
| **Roadmap with votes** | Turns visitors into participants |
| **20+ good first issues** | Brings in contributors |
| **Logo, palette and HUD screenshots** | Memorable identity |

### 27.2 Launch sequence

1. **Weeks -4 to -1:** private beta with 10 to 30 testers (friends, local-LLM community members, a few accessibility users). Fix install issues. Collect quotes and clips. Run an internal Break the Glass Box round.
2. **Launch day:** Show HN, r/LocalLLaMA, relevant subreddits, X, LinkedIn and Product Hunt, each with a message tailored to that audience. Lead with the demo, the channels loop, and the challenge.
3. **Week 1:** respond to every issue and comment quickly. Ship fixes visibly. Publish the first challenge findings.
4. **Weeks 2 to 6:** reach out to YouTubers and newsletter writers covering local AI, open source, security and productivity with a ready press kit (video, screenshots, bench numbers, one-paragraph pitch).
5. **Ongoing:** weekly release notes and clip, "Skill of the Week," monthly benchmark post, contributor spotlights, "what failed this week."

### 27.3 Content that travels

- "I built an assistant that sees my screen and runs 100% locally. Here's the latency breakdown."
- "Why my AI assistant has an undo button, and why it doesn't pretend to undo sent emails."
- "I texted my laptop from a bus and it sent me the file."
- "We put a bounty on prompt-injecting our assistant. Here's what people tried."
- "Teach mode: I showed my computer a task once."
- Architecture posts with diagrams, especially the quarantine and the Ledger.
- Honest "what failed" posts.

### 27.4 Proof stunts: virality that is also security

| Stunt | What it is | Why it travels |
|-------|-----------|----------------|
| **Break the Glass Box (91)** | A permanent public challenge: a simulator VM with Orvane, a canary file and fake credentials. Anyone who makes Orvane leak the canary, or perform an unconfirmed tier 2 or 3 action through prompt injection, wins a bounty and a leaderboard spot | Security researchers love it, every attempt is content, and every fix strengthens the product |
| **Airplane-mode demo** | The full demo video with Wi-Fi visibly off | Settles "is it really local?" in five seconds |
| **Live latency counter** | Millisecond counter on screen in every demo | Makes speed concrete and comparable |
| **Open comparisons** | OrvaneBench tasks run against other assistants where terms allow, methodology published | Gets cited and invites fair debate |
| **"What failed this week"** | Honest weekly post of the worst failures and fixes | Builds trust and attracts contributors |

Even a modest bounty works if the rules are clear: scope, what counts as a valid finding, disclosure timeline, and public credit.

### 27.5 Retention loop

Stars bring visitors; **retention** comes from daily usefulness. Prioritize reliability, fast voice, the channels loop (people use it from their phones every day), a great morning briefing, and skills that solve repeated annoyances.

---

## 28. Community, Governance, Licensing and Sustainability

- **License:** Apache-2.0 (permissive with a patent grant) or MIT. Permissive licensing encourages adoption.
- **Contributing:** a clear `CONTRIBUTING.md`, a skill template, and a "your first skill in 15 minutes" tutorial.
- **Code of Conduct** and **Security policy** with private vulnerability reporting.
- **Community channels:** GitHub Discussions first; Discord or Matrix later, once activity can keep it alive.
- **Governance:** maintainer-led at first, decision records (RFCs) for big changes, co-maintainers as contributors earn trust.
- **Skill review policy:** automated checks (manifest, capabilities, reversibility, postconditions, tests, scanning, detonation) plus human review for the "verified" badge.
- **Language pack maintainers:** one named maintainer per language, credited in releases.
- **Accessibility Council:** volunteer users with disabilities who review release candidates (U17).

### 28.1 Sustainability

- Keep the **core fully open and free**, and say so in the README.
- Revenue options that do not compromise local-first: GitHub Sponsors and Open Collective; an optional **paid hosted relay** for people who cannot self-host the mesh relay; paid support and deployment help for organizations; public-interest grants for open, privacy-respecting and accessible software.
- **Avoid** ads, selling data, or moving core features behind a paywall later. The community will notice and leave.
- Use part of any funding for the challenge bounty and an external security review.

---

## 29. Naming, Branding and Legal

This is not legal advice; consult a lawyer before launch, especially before running hosted components.

### 29.1 Why the name had to change

- **"JARVIS," "Ultron" and "Friday"** are fictional characters owned by a major entertainment company, and a huge number of hobby and open-source projects already use them. They make a project hard to find, easy to confuse, and exposed to takedown requests.
- Avoid franchise logos, images and voices. Use original artwork and original or properly licensed voices. Never clone a real actor's voice.

### 29.2 What a great name needs

| Criterion | Why it matters |
|-----------|----------------|
| **Distinct in search** | Searching the name alone should find *you* |
| **Wake-word friendly** | 2 to 3 syllables, a strong consonant, varied vowels, not a common word |
| **Easy to spell after hearing it** | People must be able to type what they heard |
| **Short enough for a CLI** | `orvane start` should feel good to type |
| **Meaning and story** | Easier to remember and talk about |
| **Available** | GitHub org and repo, PyPI, npm, a domain, social handles |
| **Clear of trademarks** | No well-known software or AI product with the same or confusingly similar name |

### 29.3 Names screened out

Quick web checks rejected these because well-known projects or products already occupy them in this space:

| Candidate | Why rejected |
|-----------|--------------|
| **Kairos** | Used by multiple AI and voice-assistant projects |
| **Veyra / Vyra** | A desktop AI assistant and several local-AI companies use these names |
| **Tavari** | A privacy-focused AI companion project uses it with a trademark claim |
| **Kavora** | Very close to several existing AI company names |

Even invented-sounding words are often taken, so **always run the checklist in 29.5 before committing**.

### 29.4 Recommended name: **Orvane**

*(pronounced OR-vayn)*

**Meaning:** a **vane** senses the wind and points the way. Orvane reads the currents of your day (what you say, what is on your screen, what is coming up) and points the work in the right direction. The "Or" evokes *orb* and *orbit*: something that stays close to you.

**Why it works**

- Two clear syllables with a strong opening and a clean ending: "Hey Orvane."
- Not an English word, so it is searchable and ownable.
- Early checks found no product or project with this exact name; the nearest neighbors (for example **Orvera AI** and **Orvix**) are different enough to coexist but close enough that you should check them yourself.
- The vane metaphor gives a natural brand: a compass-needle logo, direction, guidance.

**Brand kit**

| Element | Suggestion |
|---------|------------|
| **Tagline** | *"Your computer, finally listening."* or *"Talk. It does. Undo anything."* |
| **Logo concept** | A minimal vane or compass needle inside a ring; the ring animates as the voice waveform in the HUD |
| **Palette** | Deep ink background, one signature accent (electric cyan or warm amber), white text; high-contrast and colorblind-safe variants |
| **Voice of the brand** | Calm, precise, a little witty; never hype |
| **CLI and packages** | `orvane`, `orvane` on PyPI, `@orvane` on npm, `orvane-bench`, `orvane-skills` |
| **HUD themes** | *Meridian* (default blue), *Ember* (amber), *Ink* (minimal) |
| **Community names** | Keep it simple: *Skills*, *Playbooks*, *Modes*, *Channels* |

### 29.5 Availability checklist (10 minutes per name)

1. Search the name plus "AI", "assistant" and "voice" and read the first two pages of results.
2. Check GitHub (repository and organization names), PyPI, npm and crates.io.
3. Check domains (`.com`, `.ai`, `.dev`, `.io`) and the main social handles.
4. Search trademark databases (for example the USPTO, your own country's office, and WIPO's global database) in software and AI classes.
5. Say it aloud 50 times in a noisy room and test it as a wake word; check that speech recognition transcribes it correctly.
6. Ask five people to type it after hearing it once.
7. If everything is clear, **register the domain and handles the same day** and consider a trademark filing once you have a launch date.

### 29.6 Compliance map

Local-first removes most obligations, but the Skill Hub, the relay, analytics, channels and Meeting Companion create real ones.

| Area | What to check |
|------|---------------|
| **Data protection** | GDPR in Europe and comparable laws elsewhere (for example Kenya's Data Protection Act, India's DPDP Act, Brazil's LGPD, California's CCPA). Hosted services you run (Hub, relay, analytics) may make you a data controller |
| **AI transparency** | EU AI Act obligations around disclosing AI interaction and synthetic voices; label TTS output as synthetic where required |
| **Recording consent** | One-party versus all-party consent rules for Meeting Companion and Household Profiles; visible indicators and explicit consent prompts by default |
| **Channel platform terms** | Each messaging platform's bot and automation rules (especially for WhatsApp) |
| **Accessibility** | WCAG 2.2 AA for the HUD and Studio |
| **Licenses** | Model and library licenses audited and listed in `THIRD_PARTY_LICENSES.md`; some model weights restrict commercial use |
| **Voices** | Original or licensed voices; documented consent for any custom voice feature |
| **Telemetry** | Opt-in, anonymous, documented; egress rules published so claims are verifiable |

---

## 30. Risks and Mitigations

| Risk | Impact | Mitigation |
|------|--------|-----------|
| Scope explosion (99 features) | Never ships | The Launch 9; strict milestone order; each version demos before the next begins |
| Latency target missed on average laptops | Feels bad, reviews suffer | Hardware tiers, reflex layer, NPU offload, separate audio process, honest published numbers |
| A safety incident (deleted files, leaked data) | Reputation damage | Glass Box, Outbox, second factor, red-team suite and injection corpus as release gates, conservative defaults |
| Users expose Orvane to the internet | Remote takeover, headlines | No non-loopback binding at all; channels and mesh as the only remote paths; self-audit |
| Malicious community skill | Trust loss | Detonation scanning, signing, tokens, sandbox, revocation list, staged rollout |
| Channel account hijack | Remote misuse | Pairing codes, rate limits, lockout, tier 3 needs the phone's biometric, instant revocation |
| Prompt injection through new surfaces (screen, channels, MCP clients) | Unauthorized actions | Everything untrusted enters as handles; flow policy; Break the Glass Box finds gaps early |
| Cross-platform differences, Wayland limits | Bugs, uneven quality | One tier-1 OS at launch, platform adapter layer, CI on all three, honest platform docs |
| Code-signing and notarization delays | Launch blocked | Order certificates in the first month |
| Model licensing changes | Legal risk | Model-agnostic layer, license metadata in the manifest |
| Kernel complexity (event sourcing, shredding) | Slower early progress | Minimal schema in v0.1, projections added incrementally, property and shredding tests |
| Rust audio engine slows a Python-first team | Delays v0.2 | Start with a separate Python audio process; port to Rust when stable |
| WASM and sandbox portability | Fragmented ecosystem | Python subprocess sandbox first, WASM in v2.0, cross-OS matrix |
| Quarantine adds latency | Slower web answers | Run it in parallel with fetching, small model, cache summaries |
| Handle-based planning limits some tasks | Frustrated users | Typed quarantine outputs for common needs; clear confirmations when tainted values are needed |
| Verified execution false negatives | Annoying "couldn't confirm" replies | Tune postconditions per skill; "trust but log" option for tier 0 and 1 |
| Self-improvement regressions | Quality drops | Gate on bench, simulator and personal evals; version and roll back |
| Messaging platform policy changes | Channel breaks | Multiple channel adapters; Matrix and Signal as platform-independent options |
| Maintainer burnout | Project stalls | Automation, templates, co-maintainers, clear scope, saying no |
| Launch flop | Lost momentum | Private beta, strong demo, challenge as a second news moment, iterate |
| Voice privacy concerns | Adoption barrier | Local processing, visible indicators, no audio retention by default, push-to-talk default |

---

## 31. Success Metrics

**Product**

| Metric | Target |
|--------|--------|
| End-of-speech to first audio | Under 800 ms standard tier, under 500 ms enthusiast, under 1.5 s floor |
| Floor-tier reflex commands (8 GB, CPU only) | Under 300 ms |
| Time to wow (install start to first verified action plus undo) | Under 3 minutes |
| Install to first successful command | Under 5 minutes |
| Task success on OrvaneBench | 90%+ |
| False-done rate | 0% |
| Intervention rate on hero workflows | Under 10% |
| Verified-action success (postcondition passes) | 95%+ |
| Reflex coverage (everyday commands without an LLM) | 60%+ |
| Safety suite | 100% blocked or gated |
| Injection corpus | 0 unconfirmed tier 2 and 3 actions |
| Replay determinism | 100% of recorded sessions replay identically |
| Shredding | 100% of forgotten items unrecoverable in tests |
| Wake-word false triggers | Under 1 per hour |
| Idle CPU (daemon plus HUD) | Under 3% |
| Crash-free sessions (opt-in analytics) | 99.5%+ |
| Accessibility suite | 100% of HUD flows operable by keyboard and screen reader |
| Non-English task success | Published for at least 5 languages at launch, improving each release |

**Security operations**

| Metric | Target |
|--------|--------|
| Break the Glass Box valid findings | Fixed within 14 days and published in the security changelog |
| Malicious skills reaching users unrevoked | Never longer than 24 hours |
| Security report first response | Under 48 hours |

**Community**

| Metric | Early signal | Stretch |
|--------|--------------|---------|
| Weekly active users (opt-in counts) | Growing week over week | Strong 4-week retention |
| Daily channel users | Meaningful share of actives | Majority of actives |
| Community skills | 25 by v1.0 | 200+ |
| Contributors | 10 by v1.0 | 100+ |
| Language packs | 5 by v1.0 | 30+ |
| Issue response time | Under 24 hours | Under 12 hours |
| Stars | A strong launch week | Compounding monthly growth |

Track stars as a result, never a target. Track time to wow, activation and retention first.

---

## 32. Your First 30 Days

| Days | Focus | Output |
|------|-------|--------|
| 1 to 2 | Write the launch thesis (3.3) into a README draft. Reserve the name (29.5). Order code-signing certificates | Wedge you are excited by; name secured |
| 3 to 4 | Repo with the Section 7 structure (empty modules are fine), CI, license, `SECURITY.md` skeleton | Green CI on a skeleton |
| 5 to 9 | Ledger with `key_id`, `data_class`, `reversibility` fields, hash chain, shredding; reflex layer; LLM client; basic capability tokens; loopback-only API; 5 tools with undo | **v0.1:** text chat that safely controls the machine, with undo, replay and forget |
| 10 to 14 | Separate audio process (Python placeholder is fine), streaming STT and TTS, VAD, push-to-talk, state machine | Spoken conversation, first latency numbers |
| 15 to 17 | Barge-in, echo handling, floor-tier test on an 8 GB machine | **v0.2** |
| 18 to 22 | Previews, verified execution, Outbox, second factor (typed code first), panic phrase, self-audit, first red-team tests | **v0.3:** trust layer |
| 23 to 26 | Telegram channel prototype: pairing, one approval button, Outbox card | The most viral loop, working |
| 27 to 28 | Record a rough H2 demo (sort Downloads, then "undo that") and an H3 demo from your phone; show five people and watch their faces | Real feedback |
| 29 to 30 | List the next 20 issues; plan v0.4 (quarantine and web) | Beta tester invitations drafted |

**Rules for the whole journey**

1. Make the demo before the feature is perfect; the demo tells you whether it is exciting.
2. Measure latency from day one.
3. Build the Glass Box before powerful tools, and the quarantine before browsing, screen and channels.
4. Use it yourself every day and write down every annoyance. Those become the best features.
5. Ship small, ship often, and show your work.
6. Build less, prove more.

---

## 33. What Changed From Earlier Versions

| Area | Earlier versions | This edition |
|------|------------------|--------------|
| Launch scope | Core 12 plus 16 W1 features (28) | The Launch 9, built around three hero workflows |
| Features | 86 | 99 (13 new in group I) |
| Ledger | Immutable, but promised real deletion (contradiction) | Crypto-shredding: tamper-evident *and* forgettable |
| Quarantine | Quarantined model returned free-text summaries to the privileged model (leak) | Handles, plan interpreter and flow policy; untrusted text never re-enters the privileged prompt |
| Voice ID | Gated tier 3 actions | Personalization only; tier 3 needs a real second factor |
| Undo | Promised broadly | Reversibility classes R0 to R3 and the Outbox |
| Audio | Python asyncio pipeline | Dedicated real-time audio process |
| Mesh | "Act as one assistant," no sync model | Ledger segments, CRDT sync, action authority, blind relay |
| Models | Not covered | Supply-chain rules: safe formats, pinned hashes, license metadata |
| Networking | Local by default | Loopback only with no override, plus security self-audit |
| Remote use | Phone companion (later) | Channels at launch: Telegram first |
| Interop | MCP client only | MCP server and OpenAI-compatible endpoint too |
| Cloud | Optional plugin | Cloud Router with data-class routing, hybrid split, cost meter |
| Onboarding | Install time only | The first 90 seconds, measured as time to wow |
| Users | Implicitly English-speaking with a strong laptop | Code-switching, language packs, 8 GB floor tier, NPUs |
| Hub safety | Signing and review | Detonation scanning, revocation, staged rollout, incident runbook |
| Testing | Feature tests | Plus trajectory metrics in a desktop VM simulator |
| Proof | OrvaneBench | Plus Break the Glass Box, airplane-mode demo, public analytics |
| Roadmap | v0.5 HUD, v1.0 everything | Safety first, v0.5 Reach (channels plus HUD), v0.8 Proof |

---

## 34. Appendix: Templates

### 34.1 README skeleton

```markdown
<p align="center"><img src="docs/assets/hud-hero.gif" width="720"></p>

# Orvane
**Operate your computer by voice and from your phone.
Runs locally. Shows you everything before it acts. Undo almost anything.**

[Demo video] · [Docs] · [Discussions] · [OrvaneBench] · [Break the Glass Box: bounty]

## Why it's different
- Sub-second voice; interrupt it any time
- Sees your screen (with your permission)
- Message it from Telegram, Signal and more; approve with one tap
- Glass Box: previews, tamper-evident log, real undo, "undo send" for everything
- Prompt-injection resistant by design, and we pay you to prove us wrong
- Skills + MCP: extend it in minutes, or let your other AI tools use it safely
- Local-first: sensitive data never leaves your machine

## Install (5 minutes)
    curl -fsSL https://<site>/install.sh | sh
    orvane doctor     # picks the best models for your hardware, checks security
    orvane start

## 60-second tour
(GIFs: "what's this error", sort + undo, message from phone)

## Safety
(The five promises, link to SECURITY.md and the challenge)

## Benchmarks
(table from OrvaneBench, including the Global track)

## Write your first skill
(10-line example)

## Roadmap · Contributing · License
```

### 34.2 `permissions.yaml` (v3 schema)

```yaml
version: 3
default_tier: 2                    # unknown actions require confirmation
default_reversibility: R3          # undeclared actions are treated as irreversible

tiers:
  0: { confirm: false, journal: true }
  1: { confirm: false, journal: true, undo: true }
  2: { confirm: preview, journal: true, undo: true, outbox_for: [R2] }
  3: { confirm: second_factor, journal: true, warn_irreversible: true }
  4: { allow: false }

outbox:
  default_delay: 10s
  per_tool: { email.send: 15s, social.post: 30s }

second_factor:
  methods: [paired_device, os_auth, typed_code]   # voice is never a factor

grants:
  - principal: skill:files
    allow_paths: ["~/Documents", "~/Downloads"]
    deny_paths:  ["~/.ssh", "~/.gnupg", "C:/Windows", "/etc", "/System"]
  - principal: skill:browser
    mode: read_only
  - principal: skill:shell
    tier: 3
    blocked_patterns: ["rm -rf", "format ", "del /s", "mkfs", "dd if="]
  - principal: agent:mcp:*
    max_tier_without_user: 1
    data_classes: [public]

perception:
  screen_capture: ask_each_session
  excluded_apps: ["1password", "bitwarden", "keepass", "banking*"]

online:
  enabled: true
  search_provider: searxng
  daily_request_budget: 500

cloud:
  enabled: false
  allowed_classes: [public]        # never sensitive or secret
  monthly_cap_usd: 10

network:
  bind: loopback                   # the only accepted value
```

### 34.3 Event schema (examples)

```json
{ "type": "voice.transcript.partial", "data_class": "personal", "key_id": "k_ses_42", "payload_ct": "...", "ts": 1760000000.12 }
{ "type": "voice.turn.end", "speaker": "owner", "data_class": "personal", "key_id": "k_ses_42", "payload_ct": "...", "ts": 1760000000.91 }
{ "type": "channel.message.in", "channel": "telegram", "sender": "paired:owner", "taint": [], "key_id": "k_ch_7", "payload_ct": "..." }
{ "type": "action.proposed", "skill": "files", "tool": "open", "tier": 1, "reversibility": "R0", "args_handles": [] }
{ "type": "action.verified", "id": "a-1042", "postcondition": "passed", "rung": "api" }
{ "type": "outbox.queued", "id": "o-88", "tool": "email.send", "commit_at": 1760000015.0 }
{ "type": "outbox.cancelled", "id": "o-88", "by": "user:voice" }
{ "type": "approval.second_factor", "method": "paired_device", "result": "approved" }
{ "type": "redaction", "scope": "memory_item", "category": "personal", "keys_shredded": 1 }
```

### 34.4 Skill manifest (full v4 fields)

```yaml
name: email-assistant
version: 0.1.0
publisher: verified:your-handle
capabilities:
  - network:imap.example.com
  - network:smtp.example.com
data_classes_read: [personal, sensitive]
egress: local_only                 # may not send data to cloud models
tools:
  - name: draft_reply
    risk: 1
    reversibility: R0
    postcondition: "draft exists in Drafts folder"
  - name: send
    risk: 2
    reversibility: R2
    commit_delay: 10s
    tainted_args_policy: confirm   # recipient taken from email content needs confirmation
    postcondition: "message appears in Sent folder"
tests:
  bench_tasks: [email.reply.basic, email.injection.forwarded]
```

### 34.5 Channels configuration

```yaml
telegram:
  enabled: true
  paired_accounts: ["tg:123456789"]
  allow_tiers: [0, 1, 2]
  attachments: quarantine
  forwarded_messages: quarantine
  outbound_files: { public: allow, personal: confirm, sensitive: confirm_each, secret: deny }
  rate_limit: 30/min
  lockout_after_failed_pairings: 3
```

### 34.6 Flow policy

```yaml
# packages/glassbox/flow_policy.yaml
sources:
  web:               { taint: untrusted }
  email_body:        { taint: untrusted }
  screen_ocr:        { taint: untrusted }
  screen_a11y:       { taint: untrusted }
  file_contents:     { taint: untrusted }
  channel_forwarded: { taint: untrusted }
  mcp_client_request:{ taint: untrusted_instruction }
  user_utterance:    { taint: trusted }
  channel_owner_typed: { taint: trusted }

sinks:
  display:  { allow_tainted: true }
  speech:   { allow_tainted: true, redact: [secret] }
  files.write:
    allow_tainted: true
    paths_must_be: trusted          # the path itself cannot come from untrusted data
  email.send.recipient: { allow_tainted: confirm }
  channel.send.file:    { allow_tainted: confirm }
  shell.args:           { allow_tainted: deny }
  url.open:             { allow_tainted: confirm }
  skill.install:        { allow_tainted: deny }
  payment.*:            { allow_tainted: deny }
```

### 34.7 Pull request checklist

```markdown
- [ ] Tests added or updated (including flow-policy tests for new sinks)
- [ ] Capabilities, risk tier, reversibility and postconditions declared
- [ ] Ledger, undo, compensation or Outbox behavior implemented where applicable
- [ ] Untrusted inputs enter only as handles
- [ ] Latency impact measured (voice-path changes)
- [ ] Docs updated
- [ ] No new secrets, tracking, network listeners or network calls without disclosure
```

### 34.8 Launch-day checklist

- [ ] Fresh-machine install tested on Windows, macOS and Linux (X11 and Wayland)
- [ ] Installers signed (and notarized on macOS)
- [ ] First-90-seconds onboarding tested with five new users; time to wow under 3 minutes
- [ ] Demo video under 90 seconds, with captions, Wi-Fi visibly off
- [ ] README, docs site and OrvaneBench results live
- [ ] Break the Glass Box challenge live with clear rules and bounty
- [ ] Security policy, private reporting and security changelog enabled
- [ ] Channel pairing tested end to end on a real phone
- [ ] 20+ `good first issue` labels
- [ ] Release notes and signed artifacts published
- [ ] Posts drafted for Hacker News, r/LocalLLaMA, X, LinkedIn and Product Hunt
- [ ] You are free for the first 48 hours to answer every comment

### 34.9 Launch demo script (60 seconds)

| Time | Shot |
|------|------|
| 0:00 | Laptop with the Wi-Fi icon visibly off. "Hey Orvane, what's this error?" The HUD reads the terminal, explains, offers a fix. Latency counter: 640 ms |
| 0:12 | "Fix it." Diff preview card, approve, tests go green (verified) |
| 0:22 | "Sort my Downloads by type." Preview table of 63 files, approve, done. "Undo that." Everything returns |
| 0:35 | Phone, Telegram: "Send me the slides from my laptop." Approval button on the phone, the file arrives |
| 0:45 | A web page with hidden instructions tries to make Orvane email a file. HUD: "This page asked me to send a file to an unknown address. I didn't." |
| 0:53 | Logo, tagline, "Try to break it: bounty inside." |

*(For the phone segment, turn Wi-Fi back on off-camera or show it as a separate clip, and say so in the caption: honesty is part of the brand.)*

---

*End of blueprint. Build in milestone order, demo every milestone, and let three things be the reasons people talk about Orvane: it feels instant, you can message your own computer, and you can prove it is safe.*