"""Anril in WhatsApp: a business owner runs Anril by messaging Anril's own number.

Two businesses are in play on every message, and mixing them up is the one mistake to avoid:
  - the ASSISTANT's tenant owns the number the owner texts (Anril itself). Only send.py uses it.
  - the OWNER's tenant is the business being changed. It always comes from the owner's link row
    (links.py), never from the webhook.

  links.py    connect a phone, and who a phone may act for
  inbound.py  one message in: a tap, a yes/no, a reply to a customer, or a typed request
  agent.py    the one AI call that picks actions from the list (it never changes anything)
  actions/    what can be done: prepare (show before -> after), run, undo
  alerts.py   what Anril tells the owner, at most one message per customer per day
  send.py     messages to the owner
"""
