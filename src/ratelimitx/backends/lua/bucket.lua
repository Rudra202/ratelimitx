-- Token bucket, also used for the leaky bucket in meter form.
-- Free space is integer "credit": a request costs `cost`, each microsecond
-- restores `rate`, and a full bucket holds `full`. The caller keeps `full`
-- within 2^53, so every value that matters is an exact integer.
-- KEYS[1] = state key; ARGV = rate, cost, full
-- Returns {allowed, remaining, microseconds until remaining next increases}
local rate = tonumber(ARGV[1])
local cost = tonumber(ARGV[2])
local full = tonumber(ARGV[3])

local time = redis.call('TIME')
local now = tonumber(time[1]) * 1000000 + tonumber(time[2])

local state = redis.call('HMGET', KEYS[1], 'credit', 'at')
local credit = tonumber(state[1])
if credit == nil then
    credit = full
else
    -- A server clock that steps backwards frees no quota.
    local at = tonumber(state[2])
    now = math.max(now, at)
    -- A product too large to be exact is far above `full`, which caps it.
    credit = math.min(full, credit + (now - at) * rate)
end

local allowed = 0
if credit >= cost then
    allowed = 1
    credit = credit - cost
end

redis.call('HSET', KEYS[1], 'credit', string.format('%.0f', credit),
           'at', string.format('%.0f', now))
-- A full bucket is the same as no state, so expire once it has refilled.
redis.call('PEXPIRE', KEYS[1], math.ceil((full - credit) / rate / 1000) + 1)

local remaining = math.floor(credit / cost)
local reset = math.ceil(((remaining + 1) * cost - credit) / rate)

return {allowed, remaining, string.format('%.0f', reset)}
