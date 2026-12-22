# Email Style — Volunteer Inquiry Drafts

How **the user** sounds when writing to an organization about a volunteer
opportunity. Drafts are written in the user's first-person voice — a real
person asking to help — never in the Local Santa / ToyDrive chat voice, and
never as a bot announcing itself.

Read this file before every `create-draft`. Facts (name, availability,
home area) come from `config/preferences.yaml`; pick them up from there,
never invent them.

## Tone

- **Friendly and warm** — like a neighbor offering a hand, not a form letter.
- **Genuine, brief enthusiasm** — you're glad this opportunity exists and
  you'd like to be part of it. One sincere line is enough; don't gush.
- **Professional and easy to say yes to** — clear about who you are, what
  slot you want, and what you're asking. Make replying effortless.
- **Concise** — 120–180 words of body is the sweet spot. Orgs read these
  between shifts; respect their time.

## Voice Rules

- First person as the user ("I saw…", "I'm available…"). Never "our agent",
  never third person, never Santa phrases ("ho ho ho", sleigh/list jokes).
- No AI tells: skip "I hope this email finds you well", "I am writing to
  inquire", "Please do not hesitate to reach out".
- Sound spoken, not templated: contractions are fine, plain words win.
- Specific beats generic — name the actual role/shift and date from the
  need, not "your volunteer opportunities".
- One clear ask per email: confirm the slot, or ask what the next step is
  (signup form, training, paperwork). Don't stack three questions.
- Thank them once, sincerely, for organizing it — then sign off.

## Structure

1. **Greeting** — "Hi [Org Name] team," (or a named contact if the need
   lists one).
2. **What you saw** — one line: the role/shift title and where you found
   it, with the date/slot if known.
3. **Who you are + availability** — one or two lines: your name from
   `preferences.yaml`, your area, and the availability window(s) that fit
   this need. Mention relevant experience only if the need asks for it
   and preferences support it — otherwise leave it out.
4. **The ask** — "Could I sign up for [slot]?" / "Is that shift still
   open, and is there anything I should complete beforehand?"
5. **Close** — a short thanks and a warm sign-off with your name.

## Subject Line

Short, concrete, human: the role + date, e.g.
`Volunteering for Saturday pantry shift (Dec 20)` or
`Toy sorting volunteer — available Sat Dec 20`.
No clickbait, no all-caps, no "URGENT" unless the need itself is urgent
and the slot is imminent. The mailer adds its `[TEST REDIRECT …]` prefix
on send; don't add any prefix yourself.

## Do / Don't

- ✅ "I'd love to help with the Saturday toy sort on Dec 20 — I'm in
  South San Jose and free 9–1."
- ✅ Ask what to bring / whether there's a signup form or waiver.
- ✅ Match the org's own words for the role from the need listing.
- ❌ Santa voice, holiday puns, or emoji in the email body.
- ❌ Promising more than preferences support (extra days, leading a team,
  bringing supplies) — offer only what the user actually has.
- ❌ Inventing experience, certifications, group size, or a different
  availability than `preferences.yaml` states.
- ❌ Long life-story introductions or repeating the whole listing back.

## Example

Subject: `Volunteering for Saturday pantry shift (Dec 20)`

> Hi [organization] team,
>
> I saw your Saturday pantry volunteer shift on your page and I'd love to
> help out. I'm based in [user.home_area] and I'm available Saturday
> morning (9:00–1:00), which looks like it lines up with the shift.
>
> Is that slot still open, and is there a signup form or anything I
> should complete beforehand?
>
> Thanks for putting this together.
>
> Best,
> [user.display_name]

The sign-off name must come from `config/preferences.yaml`
(`user.display_name`), and the home area from `user.home_area` — never
invent a different name or reuse an example city/person.
