/**
 * Meta's WhatsApp error codes in plain words. An exact copy of META_CODE_TEXT in
 * backend/app/services/send_reasons.py: change both together.
 * backend/tests/test_send_reasons_codes.py fails if they ever differ.
 */
export const META_CODE_TEXT: Record<string, string> = {
  "131026": "WhatsApp couldn't deliver to this number. Check that it is on WhatsApp.",
  "131030": "This number isn't on your WhatsApp test list yet.",
  "131056": "WhatsApp is slowing this account down. Try again in a minute.",
  "130429": "WhatsApp is slowing this account down. Try again in a minute.",
  "132000": "The template and its values don't match. Check the message's variables.",
  "132001": "WhatsApp can't find this template. It may have been deleted.",
  "132005": "The template and its values don't match. Check the message's variables.",
  "132012": "The template and its values don't match. Check the message's variables.",
  "190": "Your WhatsApp connection has expired. Reconnect it in Settings.",
  "131047": "More than 24 hours since their last message, so WhatsApp needs an approved template",
  "131049": "Meta held it back so this person doesn't get too many marketing messages. Try again in a few days",
  "131048": "Too many messages were reported as spam; Meta slowed sending",
  "131050": "They turned off marketing messages from businesses",
  "131042": "A payment problem on your Meta account",
  "131058": "This template can only be sent from Meta's public test numbers.",
  "133010": "The sending number isn't registered on WhatsApp yet.",
  "200": "Your WhatsApp connection is missing a permission. Reconnect it in Settings.",
  "10": "Your WhatsApp connection is missing a permission. Reconnect it in Settings.",
  "100": "WhatsApp refused the message details. Check the template and its values.",
  "131031": "Your WhatsApp business account is locked by Meta. Check it in Meta Business Manager.",
  "131051": "WhatsApp can't send this kind of message.",
  "131052": "The customer's media couldn't be downloaded by WhatsApp.",
  "131053": "WhatsApp couldn't upload the media in this message.",
  "131021": "The sender and the customer number are the same.",
  "131000": "WhatsApp had a problem on its side. Try again later.",
  "131016": "WhatsApp is busy right now. Try again later.",
  "130472": "WhatsApp is running an experiment, so this person can't get the message.",
  "0": "Your WhatsApp connection has expired. Reconnect it in Settings.",
  "3": "Your WhatsApp connection is missing a permission. Reconnect it in Settings.",
  "131005": "Your WhatsApp connection is missing a permission. Reconnect it in Settings.",
  "1": "WhatsApp had a problem on its side. Try again later.",
  "2": "WhatsApp had a problem on its side. Try again later.",
  "4": "WhatsApp is slowing this account down. Try again in a few minutes.",
  "80007": "WhatsApp is slowing this account down. Try again in a few minutes.",
  "131057": "Your WhatsApp account is under maintenance at Meta. Try again in a few minutes.",
  "2494100": "Your WhatsApp account is under maintenance at Meta. Try again in a few minutes.",
  "130403": "This person has blocked your business on WhatsApp.",
  "33": "This WhatsApp business number no longer exists. Reconnect your number in Settings.",
  "368": "Meta has restricted your WhatsApp account for a policy issue. Check it in Meta Business Manager.",
  "130497": "Your WhatsApp account isn't allowed to message people in this country.",
  "131037": "Your WhatsApp number's display name isn't approved yet. Check it in Meta Business Manager.",
  "131045": "The sending number isn't registered on WhatsApp yet.",
  "131008": "WhatsApp refused the message details. Check the template and its values.",
  "131009": "WhatsApp refused the message details. Check the template and its values.",
  "135000": "WhatsApp refused the message details. Check the template and its values.",
  "132018": "The template and its values don't match. Check the message's variables.",
  "132007": "Meta says this template breaks WhatsApp's rules. Edit it or make a new one.",
  "132015": "Meta paused this template for low quality. Edit it to use it again.",
  "132016": "Meta switched this template off for good. Make a new template.",
  "131063": "Marketing templates are switched off for this number in Meta.",
  "131064": "Meta limited sending because some templates were in the wrong category. It lifts after a while.",
  "131066": "Meta held back this marketing message because of the template's quality or price limit. Try again later",
  "132068": "The WhatsApp form in this message is blocked. Fix the form and send again.",
  "132069": "This WhatsApp form was sent too many times in the last hour. Try again later.",
};

/** Plain words for a Meta error code, or null when the code isn't one we know. */
export function metaErrorText(code: string | number | null | undefined): string | null {
  if (code === null || code === undefined) return null;
  return META_CODE_TEXT[String(code)] ?? null;
}
