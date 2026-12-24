-- Sliding-window log: one sorted-set member per accepted hit, scored by the
-- microsecond at which it expires.
-- KEYS[1] = state key; ARGV = requests, window (microseconds)
-- Returns {allowed, accepted hits now stored, microseconds until reset}
local requests = tonumber(ARGV[1])
local window = tonumber(ARGV[2])

local time = redis.call('TIME')
local now = tonumber(time[1]) * 1000000 + tonumber(time[2])

-- A server clock that steps backwards is held at the newest accepted hit.
local newest = redis.call('ZRANGE', KEYS[1], -1, -1, 'WITHSCORES')
if newest[2] then
    now = math.max(now, tonumber(newest[2]) - window)
end

redis.call('ZREMRANGEBYSCORE', KEYS[1], '-inf', now)
local count = redis.call('ZCARD', KEYS[1])

local allowed = 0
if count < requests then
    allowed = 1
    -- Members must be unique, or two hits in one microsecond would count once.
    local stamp = string.format('%.0f', now)
    local suffix = count
    while redis.call('ZADD', KEYS[1], 'NX', now + window, stamp .. '-' .. suffix) == 0 do
        suffix = suffix + 1
    end
    count = count + 1
    -- This entry outlives all others, so the key can expire with it.
    redis.call('PEXPIRE', KEYS[1], math.ceil(window / 1000) + 1)
end

local oldest = redis.call('ZRANGE', KEYS[1], 0, 0, 'WITHSCORES')

return {allowed, count, string.format('%.0f', tonumber(oldest[2]) - now)}
