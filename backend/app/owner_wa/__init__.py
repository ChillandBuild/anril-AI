"""Anril in WhatsApp: a business's team runs Anril by messaging the business's own primary WhatsApp number.

One number, two kinds of sender. inbound.claim takes a message only when it came in on the business's primary
number AND the phone has an active link there (and is not in customer mode); everything else is a customer and goes
the normal way. What a person may do follows their dashboard role (actions/__init__.py NEEDS, checked again at Yes).

  links.py    connect a phone, and who a phone may act for
  inbound.py  one message in: a tap, a yes/no, a reply to a customer, or a typed request
  agent.py    the one AI call that picks actions from the list (it never changes anything)
  actions/    what can be done: prepare (show before -> after), run, undo
  alerts.py   what Anril tells the owner, at most one message per customer per day
  send.py     messages to the owner
"""
