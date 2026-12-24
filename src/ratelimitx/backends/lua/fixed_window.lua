-- Fixed window that opens at the key's first request.
-- KEYS[1] = state key; ARGV = requests, window (microseconds)
-- Returns {allowed, accepted hits in this window, microseconds until reset}
local requests = tonumber(ARGV[1])
local window = tonumber(ARGV[2])

local time = redis.call('TIME')
local now = tonumber(time[1]) * 1000000 + tonumber(time[2])

local state = redis.call('HMGET', KEYS[1], 'start', 'count', 'latest')
local start = tonumber(state[1])
local count = tonumber(state[2])
if start ~= nil then
    -- A server clock that steps backwards frees no quota.
    now = math.max(now, tonumber(state[3]))
end

-- Redis expires keys to the millisecond, so the stored start time decides.
local fresh = start == nil or now >= start + window
if fresh then
    start = now
    count = 0
end

local allowed = 0
if count < requests then
    allowed = 1
    count = count + 1
end

redis.call('HSET', KEYS[1], 'start', string.format('%.0f', start), 'count', count,
           'latest', string.format('%.0f', now))
if fresh then
    redis.call('PEXPIRE', KEYS[1], math.ceil(window / 1000) + 1)
end

return {allowed, count, string.format('%.0f', start + window - now)}
