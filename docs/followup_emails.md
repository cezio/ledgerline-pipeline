# Invitation follow-up emails

The source copy of the three follow-ups sent after the demo invitation ("Reply to demo request" in
`source-data/docs/templates/sdr.md`). Create each as a HubSpot transactional email and put the three IDs in
`LEDGERLINE_HUBSPOT_FOLLOWUP_EMAIL_IDS` (in order). Each is sent from the lead's AE, with replies going to the AE.

Writing rules, from the sales playbook and the brief:
- Each email offers something different: a customer story, then other times or formats, then an open door.
- No deadlines, no "last chance", no "just bumping this", no guilt about not replying.
- No prices or discounts by email.
- Short. Every email works without the previous ones.

Custom properties available in every email: `first_name`, `company`, `sender_name`, `calendar_link`,
`firm_type`, `customer_story_title`, `customer_story_summary`, `customer_story_url`.

---

## Follow-up 1: a customer story (2 working days after the invitation)

**Subject:** How another {{firm_type}} handles billing

Hi {{first_name}},

Something that might be useful while you look at options: {{customer_story_summary}}.

They wrote it up here, including what they'd do differently: {{customer_story_url}}

If any of it sounds familiar, I'm happy to walk you through how they set it up and what that would look like
at {{company}}. My calendar is here whenever it suits: {{calendar_link}}

Best,
{{sender_name}}

---

## Follow-up 2: another time, or another format (3 working days later)

**Subject:** A different time, or a different format?

Hi {{first_name}},

The slots on my calendar don't suit everyone, so a couple of other options.

If early mornings or later in the day work better, reply with a time and I'll fit around it. If a call isn't
the right first step, I can send a short recorded walkthrough of whichever part matters most to {{company}}
instead: retainers, milestone billing, the client portal, or the QuickBooks and Xero sync.

And if the calendar does work after all: {{calendar_link}}

Best,
{{sender_name}}

---

## Follow-up 3: a short note (around day 10)

**Subject:** Leaving this with you

Hi {{first_name}},

I won't keep filling your inbox. If billing comes back up the list at {{company}}, my calendar stays open at
{{calendar_link}}, or you can reply here and it comes straight to me.

All the best,
{{sender_name}}

---

After the third email, if nothing comes back within a few working days, the lead moves to nurture with the
reason "no response". It is not disqualified.
