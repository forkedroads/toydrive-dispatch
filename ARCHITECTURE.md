# ToyDrive Dispatch — Architecture

Clean overview of how the pieces connect. Render it themed with
[Pele](https://pele.run/) (Mermaid -> themed SVG): paste the diagram
source into the [Pele Playground](https://pele.run/playground), then
apply the CSS below. The same source also renders anywhere Mermaid is
supported (GitHub, DEV, Obsidian).

## Diagram (Mermaid source)

```mermaid
flowchart TB
  subgraph YOU["You"]
    direction LR
    TG["Telegram"]
    APP["OpenClaw App"]
    BOARD["Needs Board"]
  end

  AGENT["OpenClaw Agent<br/>SOUL + toydrive skill + automations<br/>Model chain: Ember → free → DeepSeek → Gemini"]

  subgraph SB["NVIDIA OpenShell Sandbox — default-deny egress"]
    direction LR
    CLI["Deterministic CLI<br/>fetch · claim · draft · calendar"]
    DB[("SQLite DB")]
    WEB["Board web service"]
    CLI --- DB
    WEB --- DB
  end

  subgraph EXT["Outside services"]
    direction LR
    FEEDS["Nonprofit pages<br/>Idealist · Eventbrite"]
    SD["ScaleDown"]
    GCAL["Google Calendar"]
    SINK["Test email inbox"]
  end

  TG --> AGENT
  APP --> AGENT
  BOARD --> WEB
  AGENT -->|"exec tool calls"| CLI
  CLI --> FEEDS
  CLI --> SD
  CLI --> GCAL
  CLI --> SINK

  classDef core fill:#c1272d,color:#ffffff,stroke:#7f1d1d
  classDef data fill:#fef3c7,color:#292524,stroke:#d4a017
  class AGENT,CLI core
  class DB data
```

## Pele theme (paste in the Playground's CSS panel)

Christmas palette — Santa red, pine green, and gold on snow cream.
Festive, but still readable in print and on a DEV post.

```css
.pele {
  --pele-bg: #fffaf0;          /* snow cream */
  --pele-fg: #292524;          /* warm charcoal text */
  --pele-muted: #857f6b;
  --pele-line: #57534e;
  --pele-surface: #ffffff;     /* card white */
  --pele-surface-alt: #fdf0e3; /* soft gingerbread tint for bands */
  --pele-border: #d9c9a8;      /* pale gold borders */
  --pele-accent: #c1272d;      /* Santa red highlight */
  --pele-critical: #c1272d;
  --pele-series-1: #c1272d;    /* Santa red */
  --pele-series-2: #1e7d46;    /* pine green */
  --pele-series-3: #d4a017;    /* Christmas gold */
  --pele-series-4: #7c2d12;    /* cinnamon */
  --pele-radius: 10px;
}
```

Dark variant — deep pine night (same diagram, no re-render needed in Pele):

```css
.pele {
  --pele-bg: #0e2418;          /* deep pine */
  --pele-fg: #f7f3e8;          /* warm snow text */
  --pele-fg-on-light: #292524;
  --pele-muted: #b8c4b2;
  --pele-line: #d9c9a8;        /* gold lines */
  --pele-surface: #163826;     /* pine card */
  --pele-surface-alt: #1c4530;
  --pele-border: #2f6b45;
  --pele-accent: #e5484d;      /* bright holly red */
  --pele-critical: #e5484d;
  --pele-series-1: #e5484d;
  --pele-series-2: #4ade80;
  --pele-series-3: #facc15;
  --pele-series-4: #f59e0b;
  --pele-radius: 10px;
}
```

## How to read it

- **Top is you:** Telegram for alerts and approvals, the OpenClaw phone
  app (tailnet-only via Tailscale Serve), and the board in a browser
  (private token link). Everything flows downward from there.
- **The middle is split on purpose:** the Agent never executes scraped
  content directly — every fetch, claim, draft, and calendar write goes
  through the deterministic CLI inside the **OpenShell sandbox**, whose
  default-deny allowlist decides what may be reached. The board web
  service shares the same SQLite database.
- **Models only steer.** ScaleDown compresses/extracts; the model chain
  (Ember → free OpenRouter models → DeepSeek → Gemini) decides which
  CLI command to run. Email can only ever land in the test inbox, and
  calendar writes can only touch the one shared Google Calendar.
