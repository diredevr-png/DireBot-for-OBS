/*
DireBot for OBS
Copyright (C) 2026 DireBot

This program is free software; you can redistribute it and/or modify
it under the terms of the GNU General Public License as published by
the Free Software Foundation; either version 2 of the License, or
(at your option) any later version.

This program is distributed in the hope that it will be useful,
but WITHOUT ANY WARRANTY; without even the implied warranty of
MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
GNU General Public License for more details.

You should have received a copy of the GNU General Public License along
with this program. If not, see <https://www.gnu.org/licenses/>
*/

// Stopping an output without making OBS's window wait for it.
//
// obs_output_stop does nothing at all to one that's still connecting (it
// went live after you'd pressed Stop), and for one that's reconnecting it
// waits for that try to give up: 27 seconds of a frozen OBS, measured. A
// forced stop ends both, but waits as well - so those get a thread of
// their own.

#pragma once

#include <algorithm>
#include <mutex>
#include <thread>
#include <utility>
#include <vector>

#include <obs.h>

namespace direbot::obs {

namespace stop_detail {
inline std::mutex lock;
inline std::vector<std::pair<obs_output_t *, std::thread>> going;
} // namespace stop_detail

// Back straight away; the output says "stop" when it has. `now`: without
// sending what's still on its way.
inline void stop_output(obs_output_t *output, bool now = false)
{
	if (!output)
		return;
	if (!now && obs_output_active(output) && !obs_output_reconnecting(output)) {
		obs_output_stop(output);
		return;
	}
	std::lock_guard<std::mutex> l(stop_detail::lock);
	// Once each: two forced stops would both wait on one connection.
	if (std::any_of(stop_detail::going.begin(), stop_detail::going.end(),
			[output](const auto &g) { return g.first == output; }))
		return;
	obs_output_t *mine = obs_output_get_ref(output);
	if (!mine)
		return;
	stop_detail::going.emplace_back(output, std::thread([mine] {
						obs_output_force_stop(mine);
						obs_output_release(mine);
					}));
}

// Waits for a stop that's still going (null: all of them). Whether there
// was one. Always called before an output is let go, and at unload.
inline bool wait_for_stop(obs_output_t *output = nullptr)
{
	std::vector<std::thread> threads;
	{
		std::lock_guard<std::mutex> l(stop_detail::lock);
		auto &going = stop_detail::going;
		for (auto it = going.begin(); it != going.end();) {
			if (output && it->first != output) {
				++it;
				continue;
			}
			threads.push_back(std::move(it->second));
			it = going.erase(it);
		}
	}
	for (std::thread &t : threads)
		t.join();
	return !threads.empty();
}

} // namespace direbot::obs
