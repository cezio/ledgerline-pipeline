"""Custom properties on the HubSpot *lead* object that hold the pipeline's results.

They must exist in the portal (Settings > Properties > Lead properties) before running against real HubSpot.
Change a name here if the portal uses a different internal name.
"""

CATEGORY = "ledgerline_category"
CATEGORY_REASONS = "ledgerline_category_reasons"
EXISTING_CUSTOMER_ID = "ledgerline_existing_customer_id"
STRIPE_CUSTOMER_ID = "ledgerline_stripe_customer_id"
QUICKBOOKS_CUSTOMER_ID = "ledgerline_quickbooks_customer_id"
ICP_MATCH = "ledgerline_icp_match"
PREVIOUS_LEADS_COUNT = "ledgerline_previous_leads_count"
MESSAGE_INTENT = "ledgerline_message_intent"
MESSAGE_CERTAINTY = "ledgerline_message_certainty"
CALL_INVITED = "ledgerline_call_invited"
LAST_INVITATION_EMAIL_SENT_AT = "ledgerline_last_invitation_email_sent_at"
INVITATION_EMAILS_SENT = "ledgerline_invitation_emails_sent"
BOOKING_URL = "ledgerline_booking_url"
ZENDESK_TICKET_ID = "ledgerline_zendesk_ticket_id"
MEETING_ID = "ledgerline_meeting_id"
# Follow-up sequence after the invitation
FOLLOWUPS_SENT = "ledgerline_followups_sent"
LAST_FOLLOWUP_SENT_AT = "ledgerline_last_followup_sent_at"
FOLLOWUP_STOPPED_REASON = "ledgerline_followup_stopped_reason"
FOLLOWUP_STOPPED_AT = "ledgerline_followup_stopped_at"
NURTURE_REASON = "ledgerline_nurture_reason"
HIGH_PRIORITY = "ledgerline_high_priority"
# Weekly review of NO-GO leads: picked for the sample / a reviewer agreed with the disqualification. Default false.
WEEKLY_REVIEW = "ledgerline_weekly_review"
REVIEWER_AGREED = "ledgerline_reviewer_agreed"
MANUAL_REVIEW = "ledgerline_manual_review"
DISQUALIFIED = "ledgerline_disqualified"
DISQUALIFIED_REASON = "ledgerline_disqualified_reason"
# Written by the meetings/call-tracking side, not by this pipeline. Defined here so everything reads one list.
CALL_SCHEDULED_AT = "ledgerline_call_scheduled_at"
CALL_HAPPENED_AT = "ledgerline_call_happened_at"
CALL_SUCCESSFUL = "ledgerline_call_successful"

OWNER = "hubspot_owner_id"  # standard HubSpot property

ALL = [
    CATEGORY, CATEGORY_REASONS, EXISTING_CUSTOMER_ID, STRIPE_CUSTOMER_ID, QUICKBOOKS_CUSTOMER_ID, ICP_MATCH,
    PREVIOUS_LEADS_COUNT, MESSAGE_INTENT, MESSAGE_CERTAINTY, CALL_INVITED, LAST_INVITATION_EMAIL_SENT_AT,
    INVITATION_EMAILS_SENT, BOOKING_URL, ZENDESK_TICKET_ID, MEETING_ID, FOLLOWUPS_SENT, LAST_FOLLOWUP_SENT_AT,
    FOLLOWUP_STOPPED_REASON, FOLLOWUP_STOPPED_AT, NURTURE_REASON, HIGH_PRIORITY, MANUAL_REVIEW, DISQUALIFIED,
    DISQUALIFIED_REASON, CALL_SCHEDULED_AT, CALL_HAPPENED_AT, CALL_SUCCESSFUL, WEEKLY_REVIEW, REVIEWER_AGREED, OWNER,
]
