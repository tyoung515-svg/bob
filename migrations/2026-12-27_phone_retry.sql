-- Tie a retry to the exact waiting row, even if two links show the same digits.
ALTER TABLE phone_invites ADD COLUMN IF NOT EXISTS device_id bigint;
-- Existing pairs used the same transaction timestamp for both fields.
UPDATE phone_invites i SET device_id=d.id FROM phone_devices d
WHERE i.device_id IS NULL AND i.used_at=d.added_at AND i.expires_at>now()
  AND (i.lane,i.owner)=(d.lane,d.owner) AND d.allowed_at IS NULL AND d.removed_at IS NULL;
