-- 415: "Book inside the WhatsApp chat" (docs/plans/group4-chat-booking.md)
-- The owner's switch on the Booking link tab. Off for everyone until they turn it on.
-- The code works without this column (it reads the switch as off), so the order of deploy and migration is free.
ALTER TABLE public.booking_settings ADD COLUMN IF NOT EXISTS chat_on boolean NOT NULL DEFAULT false;
