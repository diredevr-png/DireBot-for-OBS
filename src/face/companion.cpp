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

#include "companion.hpp"

#include <algorithm>
#include <cctype>
#include <cmath>
#include <cstddef>

namespace direbot::face {

namespace {

float clamp01(float v)
{
	return std::isfinite(v) ? std::max(0.0f, std::min(1.0f, v)) : 0.0f;
}
float smooth(float u)
{
	u = clamp01(u);
	return u * u * (3 - 2 * u);
}
float kept(float v, float lo, float hi, float fallback)
{
	return std::isfinite(v) ? std::max(lo, std::min(hi, v)) : fallback;
}
std::string lowered(const std::string &s)
{
	std::string out;
	out.reserve(s.size());
	for (char c : s)
		out.push_back((char)std::tolower((unsigned char)c));
	return out;
}
// A name's words, lower case: split where it isn't a letter or digit, and
// where a small letter meets a capital ("WolfCome" -> wolf, come).
std::vector<std::string> words_of(const std::string &name)
{
	std::vector<std::string> out;
	std::string word;
	char before = 0;
	for (char c : name) {
		const unsigned char u = (unsigned char)c;
		if (!std::isalnum(u)) {
			if (!word.empty())
				out.push_back(word);
			word.clear();
		} else {
			if (std::isupper(u) && before && std::islower((unsigned char)before) && !word.empty()) {
				out.push_back(word);
				word.clear();
			}
			word.push_back((char)std::tolower(u));
		}
		before = c;
	}
	if (!word.empty())
		out.push_back(word);
	return out;
}
// A clip's time over and over (a loop), from 0 to under its length.
float looped(float t, float length)
{
	if (!(length > 0) || !std::isfinite(t))
		return 0;
	const float r = std::fmod(t, length);
	return r < 0 ? r + length : r;
}

const char *const CLIP_NAMES[COMPANION_CLIPS] = {"come", "idle", "pet", "go", "scared"};
// Each kind's usual names, its own first.
// clang-format off
const std::vector<std::vector<std::string>> USUAL = {
	{"come", "arrive", "enter", "in"},
	{"idle", "sit", "loop", "breathe"},
	{"pet", "pat", "happy"},
	{"go", "leave", "exit", "out"},
	{"scared", "flee", "run", "bolt"},
};
// clang-format on

// How long a move eases in and out (as react.hpp's moves do).
float ease_in_of(float length)
{
	return move_ease_in(length);
}
float ease_out_of(float length)
{
	return move_ease_out(length);
}

} // namespace

const char *companion_clip_name(int kind)
{
	return kind >= 0 && kind < COMPANION_CLIPS ? CLIP_NAMES[kind] : "";
}

const char *companion_phase_name(CompanionPhase p)
{
	switch (p) {
	case CompanionPhase::Coming:
		return "coming";
	case CompanionPhase::Out:
		return "out";
	case CompanionPhase::Going:
		return "going";
	default:
		return "away";
	}
}

CompanionClips companion_clips(const Model &m, const std::string asked[COMPANION_CLIPS])
{
	CompanionClips out;
	const int n = (int)m.animations.size();
	std::vector<char> taken(n, 0);
	auto set = [&](int kind, int a) {
		out.clip[kind].index = a;
		out.clip[kind].length =
			std::max(0.0f, std::isfinite(m.animations[a].length) ? m.animations[a].length : 0);
		taken[a] = 1;
	};
	// As asked (any case): the one so named.
	for (int k = 0; k < COMPANION_CLIPS; k++) {
		if (!asked || asked[k].empty())
			continue;
		const std::string want = lowered(asked[k]);
		for (int a = 0; a < n; a++)
			if (lowered(m.animations[a].name) == want) {
				set(k, a);
				break;
			}
	}
	if (n == 1 && out.clip[CLIP_IDLE].index < 0 && !taken[0]) {
		bool any = false;
		for (int k = 0; k < COMPANION_CLIPS; k++)
			any = any || out.clip[k].index >= 0;
		if (!any) {
			set(CLIP_IDLE, 0);
			return out;
		}
	}
	// The rest by their usual names: first a name that's just the word,
	// then one with it among its words - each kind's own word before the
	// others, so "run_in" is a come only if nothing's called "come".
	std::vector<std::vector<std::string>> words(n);
	std::vector<std::string> whole(n);
	for (int a = 0; a < n; a++) {
		words[a] = words_of(m.animations[a].name);
		whole[a] = lowered(m.animations[a].name);
	}
	size_t most = 0;
	for (const auto &w : USUAL)
		most = std::max(most, w.size());
	for (int pass = 0; pass < 2; pass++)
		for (size_t rank = 0; rank < most; rank++)
			for (int k = 0; k < COMPANION_CLIPS; k++) {
				if (out.clip[k].index >= 0 || rank >= USUAL[k].size())
					continue;
				const std::string &word = USUAL[k][rank];
				for (int a = 0; a < n; a++) {
					if (taken[a])
						continue;
					const bool hit = pass == 0 ? whole[a] == word
								   : std::find(words[a].begin(), words[a].end(),
									       word) != words[a].end();
					if (hit) {
						set(k, a);
						break;
					}
				}
			}
	return out;
}

bool CompanionPlayer::come(bool instant)
{
	if (instant) {
		const bool was_out = phase_ == CompanionPhase::Out && !go_after_;
		phase_ = CompanionPhase::Out;
		t_ = 0;
		idle_t_ = 0;
		come_after_ = go_after_ = false;
		if (!was_out) {
			petting_ = pet_again_ = moving_ = false;
			held_.clear();
		}
		return !was_out;
	}
	switch (phase_) {
	case CompanionPhase::Out:
		return false;
	case CompanionPhase::Coming:
		// Asked to go once it's here: it stays after all.
		if (go_after_) {
			go_after_ = false;
			return true;
		}
		return false;
	case CompanionPhase::Going:
		// It comes back once it's gone.
		if (come_after_)
			return false;
		come_after_ = true;
		return true;
	default:
		break;
	}
	petting_ = pet_again_ = moving_ = false;
	start_coming();
	return true;
}

void CompanionPlayer::start_coming()
{
	t_ = 0;
	idle_t_ = 0;
	held_.clear();
	come_after_ = go_after_ = false;
	if (clips_[CLIP_COME].index >= 0 && clips_[CLIP_COME].length > 0) {
		phase_ = CompanionPhase::Coming;
	} else {
		phase_ = CompanionPhase::Out;
	}
}

bool CompanionPlayer::go(bool scared, bool instant)
{
	if (instant) {
		const bool was_away = phase_ == CompanionPhase::Away && !come_after_;
		reset();
		return !was_away;
	}
	switch (phase_) {
	case CompanionPhase::Away:
		return false;
	case CompanionPhase::Going:
		// Asked to come back after: it stays gone after all.
		if (come_after_) {
			come_after_ = false;
			return true;
		}
		return false;
	case CompanionPhase::Coming:
		// It goes once it's here (no jump from half way in).
		if (go_after_)
			return false;
		go_after_ = true;
		go_scared_ = scared;
		return true;
	default:
		break;
	}
	start_going(scared);
	return true;
}

void CompanionPlayer::start_going(bool scared)
{
	go_after_ = false;
	going_ = scared && clips_[CLIP_SCARED].index >= 0 && clips_[CLIP_SCARED].length > 0 ? CLIP_SCARED : CLIP_GO;
	if (clips_[going_].index < 0 || !(clips_[going_].length > 0)) {
		// Neither: straight away.
		const bool back = come_after_;
		reset();
		if (back)
			start_coming();
		return;
	}
	phase_ = CompanionPhase::Going;
	t_ = 0;
	pet_again_ = false;
}

bool CompanionPlayer::pet()
{
	if (phase_ != CompanionPhase::Out || go_after_)
		return false;
	if (clips_[CLIP_PET].index < 0 || !(clips_[CLIP_PET].length > 0))
		return true;
	if (petting_) {
		// Patted again while it's still being patted: once more after.
		pet_again_ = true;
		return true;
	}
	petting_ = true;
	pet_t_ = 0;
	return true;
}

bool CompanionPlayer::play(int index, float length)
{
	if (phase_ != CompanionPhase::Out || go_after_ || moving_)
		return false;
	if (index < 0 || !(length > 0) || !std::isfinite(length))
		return false;
	move_.index = index;
	move_.length = length;
	moving_ = true;
	move_t_ = 0;
	return true;
}

bool CompanionPlayer::hold(int index, float length, float from, float to, float fade, float up, bool has_up)
{
	if (phase_ != CompanionPhase::Out || go_after_)
		return false;
	if (index < 0 || !(length > 0) || !std::isfinite(length))
		return false;
	const bool own_up = has_up && std::isfinite(up);
	if (!held_.empty() && held_.back().way == HeldWay::Holding && held_.back().clip.index == index) {
		// The one it holds, again (its height changed - dragged on DireBot's
		// Place it page): held on as it is, at its new up.
		held_.back().has_up = own_up;
		held_.back().up = own_up ? std::max(-3.0f, std::min(3.0f, up)) : 0;
		return true;
	}
	Held h;
	h.clip.index = index;
	h.clip.length = length;
	// Its part held over and over: inside it and some of it, else all of it.
	const bool part = std::isfinite(from) && std::isfinite(to) && from >= 0 && to <= length && to - from >= 0.05f;
	h.from = part ? from : 0;
	h.to = part ? to : length;
	// A part of it (a nap's sleeping) doesn't end as it starts: its last
	// moments blend into its first ones as it goes round. All of it (a
	// flight) is made to go round.
	h.blend = part && (from > 0 || to < length) ? std::min(0.5f, 0.3f * (h.to - h.from)) : 0;
	h.fade = std::isfinite(fade) && fade > 0 ? std::min(fade, 5.0f) : ease_in_of(length);
	h.has_up = own_up;
	h.up = own_up ? std::max(-3.0f, std::min(3.0f, up)) : 0;
	// The one held there stays as it is under it while it comes in (a
	// cross fade straight from one to the other), and goes once it's all
	// there. One let go of plays on to its end as it was (a nap's waking
	// never goes back to sleep under it), as one fading out fades.
	for (Held &o : held_)
		if (o.way == HeldWay::Holding) {
			o.way = HeldWay::Under;
			o.out_from = o.amount;
		}
	// Far more than can show at once: the oldest go.
	while (held_.size() >= 4)
		held_.erase(held_.begin());
	held_.push_back(h);
	return true;
}

bool CompanionPlayer::let_go()
{
	if (held_.empty() || held_.back().way != HeldWay::Holding)
		return false;
	Held &h = held_.back();
	// The ones under it (still there while it came in) fade out with it.
	for (Held &o : held_)
		if (o.way == HeldWay::Under) {
			o.way = HeldWay::FadingOut;
			o.out_age = 0;
			o.out_fade = h.fade;
		}
	if (h.to < h.clip.length - 1e-3f) {
		// More after its part (waking): on to its end - once round first
		// if it's blending its end into its start now.
		h.way = HeldWay::PlayingOn;
		h.wrap = h.blend > 0 && h.t > h.to - h.blend;
	} else {
		h.way = HeldWay::FadingOut;
		h.out_age = 0;
		h.out_from = h.amount;
		h.out_fade = h.fade;
	}
	return true;
}

int CompanionPlayer::holding() const
{
	return !held_.empty() && held_.back().way == HeldWay::Holding ? held_.back().clip.index : -1;
}

float CompanionPlayer::hold_left() const
{
	float most = 0;
	for (const Held &h : held_) {
		float left = 0;
		switch (h.way) {
		case HeldWay::Holding:
			return -1;
		case HeldWay::PlayingOn:
			// Round once more first if it was blending.
			left = h.wrap ? (h.to - h.t) + (h.clip.length - h.from - h.blend) : h.clip.length - h.t;
			break;
		case HeldWay::FadingOut:
			left = h.out_fade - h.out_age;
			break;
		case HeldWay::Under:
			break;
		}
		most = std::max(most, left);
	}
	return std::max(0.0f, most);
}

void CompanionPlayer::step_holds(float dt)
{
	for (size_t i = 0; i < held_.size();) {
		Held &h = held_[i];
		const float L = h.clip.length;
		h.age += dt;
		h.t += dt;
		bool done = false;
		if (h.way == HeldWay::PlayingOn && !h.wrap) {
			done = h.t >= L;
		} else if (h.t >= h.to) {
			// Round again, from as far in as its blend went (its start's
			// first moments were already showing).
			h.t = h.from + h.blend + looped(h.t - h.to, std::max(1e-3f, h.to - h.from - h.blend));
			h.wrap = false;
		}
		float k = smooth(h.age / std::max(1e-4f, h.fade));
		if (h.way == HeldWay::PlayingOn) {
			const float fo = ease_out_of(L);
			if (h.t > L - fo)
				k *= smooth((L - h.t) / std::max(1e-4f, fo));
		} else if (h.way == HeldWay::Under) {
			k = h.out_from;
		} else if (h.way == HeldWay::FadingOut) {
			h.out_age += dt;
			k = h.out_from * (1 - smooth(h.out_age / std::max(1e-4f, h.out_fade)));
			done = h.out_age >= h.out_fade;
		}
		h.amount = clamp01(k);
		if (done)
			held_.erase(held_.begin() + static_cast<std::ptrdiff_t>(i));
		else
			i++;
	}
	// What's under one that shows all the way doesn't show at all: gone.
	for (size_t i = held_.size(); i-- > 1;)
		if (held_[i].amount >= 1) {
			held_.erase(held_.begin(), held_.begin() + static_cast<std::ptrdiff_t>(i));
			break;
		}
}

float CompanionNow::up_over(float base) const
{
	float up = std::isfinite(base) ? base : 0;
	for (const Up &u : ups)
		up += clamp01(u.amount) * ((u.own ? u.up : base) - up);
	return up;
}

void CompanionPlayer::reset()
{
	phase_ = CompanionPhase::Away;
	t_ = idle_t_ = pet_t_ = move_t_ = 0;
	going_ = CLIP_GO;
	petting_ = pet_again_ = moving_ = false;
	come_after_ = go_after_ = go_scared_ = false;
	held_.clear();
}

CompanionNow CompanionPlayer::step(float dt)
{
	const float s = std::isfinite(dt) ? std::max(0.0f, std::min(dt, 1.0f)) : 0.0f;
	// A long step may finish more than one thing: each in turn.
	float left = s;
	for (int guard = 0; guard < 8; guard++) {
		if (phase_ == CompanionPhase::Coming) {
			const float L = clips_[CLIP_COME].length;
			const float idle_from = L - ease_out_of(L);
			const float before = t_;
			const float to = t_ + left;
			if (to >= idle_from && before < idle_from)
				idle_t_ = looped(clips_[CLIP_IDLE].length - ease_out_of(L) + (to - idle_from),
						 clips_[CLIP_IDLE].length);
			else if (before >= idle_from)
				idle_t_ = looped(idle_t_ + left, clips_[CLIP_IDLE].length);
			if (to < L) {
				t_ = to;
				left = 0;
				break;
			}
			// Here: sitting, its idle on from where it's got to.
			left = to - L;
			phase_ = CompanionPhase::Out;
			t_ = 0;
			idle_t_ = looped(left, clips_[CLIP_IDLE].length);
			if (go_after_) {
				start_going(go_scared_);
				continue;
			}
			break;
		}
		if (phase_ == CompanionPhase::Going) {
			const float L = clips_[going_].length;
			idle_t_ = looped(idle_t_ + left, clips_[CLIP_IDLE].length);
			if (petting_) {
				pet_t_ += left;
				if (pet_t_ >= clips_[CLIP_PET].length)
					petting_ = false;
			}
			step_move(left);
			step_holds(left);
			if (t_ + left < L) {
				t_ += left;
				left = 0;
				break;
			}
			left = t_ + left - L;
			const bool back = come_after_;
			reset();
			if (back) {
				start_coming();
				continue;
			}
			break;
		}
		if (phase_ == CompanionPhase::Out) {
			idle_t_ = looped(idle_t_ + left, clips_[CLIP_IDLE].length);
			step_move(left);
			step_holds(left);
			if (petting_) {
				pet_t_ += left;
				const float L = clips_[CLIP_PET].length;
				if (pet_t_ >= L) {
					if (pet_again_) {
						pet_again_ = false;
						pet_t_ = std::min(pet_t_ - L, L);
					} else {
						petting_ = false;
						pet_t_ = 0;
					}
				}
			}
		}
		left = 0;
		break;
	}
	CompanionNow out;
	out.phase = phase_;
	out.shown = phase_ != CompanionPhase::Away;
	out.busy = phase_ == CompanionPhase::Coming || phase_ == CompanionPhase::Going;
	out.petting = petting_;
	out.move = moving_ ? move_.index : -1;
	out.hold = holding();
	for (const Held &h : held_) {
		CompanionNow::Up u;
		u.amount = h.amount;
		u.up = h.up;
		u.own = h.has_up;
		out.ups.push_back(u);
	}
	out.camera = phase_ == CompanionPhase::Coming || phase_ == CompanionPhase::Out ||
		     (phase_ == CompanionPhase::Going && (come_after_ || t_ < clips_[going_].length * 0.5f));
	moves(out);
	return out;
}

void CompanionPlayer::step_move(float dt)
{
	if (!moving_)
		return;
	move_t_ += dt;
	if (move_t_ >= move_.length) {
		moving_ = false;
		move_t_ = 0;
	}
}

void CompanionPlayer::moves(CompanionNow &out) const
{
	const CompanionClip &idle = clips_[CLIP_IDLE];
	auto add = [&out](const CompanionClip &c, float t, float amount) {
		if (c.index < 0 || !(amount > 0))
			return;
		MoveNow m;
		m.animation = c.index;
		m.time = std::max(0.0f, std::min(t, c.length));
		m.amount = clamp01(amount);
		out.moves.push_back(m);
	};
	switch (phase_) {
	case CompanionPhase::Coming: {
		const CompanionClip &come = clips_[CLIP_COME];
		add(come, t_, 1);
		const float fo = ease_out_of(come.length);
		const float from = come.length - fo;
		if (t_ >= from)
			add(idle, idle_t_, smooth((t_ - from) / std::max(1e-4f, fo)));
		break;
	}
	case CompanionPhase::Out:
	case CompanionPhase::Going: {
		add(idle, idle_t_, 1);
		// Its held moves in place of its sitting (oldest first), under
		// its pats and its own moves.
		for (const Held &h : held_) {
			const bool round = h.blend > 0 && h.t > h.to - h.blend &&
					   (h.way != HeldWay::PlayingOn || h.wrap);
			if (!round) {
				add(h.clip, h.t, h.amount);
				continue;
			}
			// Its end blending into its start (each over what's under it
			// as much as it shows: a over everything, split 1-s : s).
			const float s = smooth((h.t - (h.to - h.blend)) / h.blend);
			const float a = h.amount, under = 1 - a * s;
			add(h.clip, h.t, under > 1e-4f ? a * (1 - s) / under : 1.0f);
			add(h.clip, h.from + (h.t - (h.to - h.blend)), a * s);
		}
		if (petting_) {
			const CompanionClip &pet = clips_[CLIP_PET];
			const float fi = ease_in_of(pet.length), fo = ease_out_of(pet.length);
			float k = 1;
			if (pet_t_ < fi)
				k = smooth(pet_t_ / fi);
			else if (pet_t_ > pet.length - fo)
				k = smooth((pet.length - pet_t_) / fo);
			add(pet, pet_t_, k);
		}
		if (moving_) {
			// One of its own moves (a howl): eased in and out over its
			// sitting (and a pat), as react.hpp's moves are.
			const float fi = ease_in_of(move_.length), fo = ease_out_of(move_.length);
			float k = 1;
			if (move_t_ < fi)
				k = smooth(move_t_ / fi);
			else if (move_t_ > move_.length - fo)
				k = smooth((move_.length - move_t_) / fo);
			add(move_, move_t_, k);
		}
		if (phase_ == CompanionPhase::Going) {
			const CompanionClip &go = clips_[going_];
			const float fi = ease_in_of(go.length);
			add(go, t_, t_ < fi ? smooth(t_ / fi) : 1.0f);
		}
		break;
	}
	default:
		break;
	}
}

CompanionPlace sensible_place(const CompanionPlace &p)
{
	CompanionPlace out;
	out.size = kept(p.size, 0.05f, 3, 0.7f);
	out.side = std::isfinite(p.side) && p.side > 0 ? 1.0f : -1.0f;
	out.made_for = std::isfinite(p.made_for) && p.made_for > 0 ? 1.0f : -1.0f;
	out.distance = kept(p.distance, -3, 3, 0.32f);
	out.forward = kept(p.forward, -3, 3, 0);
	out.turn = kept(p.turn, -180, 180, 0);
	out.up = kept(p.up, -3, 3, 0);
	return out;
}

namespace {
// A box turned by `q`: the box round its turned corners.
void turned_box(const Bounds &b, Quat q, V3 &lo, V3 &hi)
{
	lo = {1e30f, 1e30f, 1e30f};
	hi = {-1e30f, -1e30f, -1e30f};
	for (int i = 0; i < 8; i++) {
		const V3 c{(i & 1) ? b.high.x : b.low.x, (i & 2) ? b.high.y : b.low.y, (i & 4) ? b.high.z : b.low.z};
		const V3 r = rotate(q, c);
		lo = {std::min(lo.x, r.x), std::min(lo.y, r.y), std::min(lo.z, r.z)};
		hi = {std::max(hi.x, r.x), std::max(hi.y, r.y), std::max(hi.z, r.z)};
	}
}
} // namespace

M4 companion_place(const Bounds &its_box, Quat its_facing, const Bounds &stands, Quat facing, const M4 &rest_place,
		   const CompanionPlace &place)
{
	const CompanionPlace p = sensible_place(place);
	// The character, facing +z: its floor, middle and height.
	V3 cl{-0.25f, 0, -0.15f}, ch{0.25f, 1.7f, 0.15f};
	if (stands.found)
		turned_box(stands, facing, cl, ch);
	const float height = std::max(1e-4f, ch.y - cl.y);
	// It, facing +z: its bottom's middle and its height.
	V3 il{-0.25f, 0, -0.25f}, ih{0.25f, 1, 0.25f};
	if (its_box.found)
		turned_box(its_box, its_facing, il, ih);
	const float its_height = std::max(1e-6f, ih.y - il.y);
	const V3 anchor{(il.x + ih.x) * 0.5f, il.y, (il.z + ih.z) * 0.5f};
	const float k = p.size * height / its_height;
	const V3 spot{(cl.x + ch.x) * 0.5f + p.side * p.distance * height, cl.y + p.up * height,
		      (cl.z + ch.z) * 0.5f + p.forward * height};
	const float D = 3.14159265f / 180;
	// Turned towards the character on the side it's made for; then, on the
	// other side, all of it mirrored (its turn too).
	const M4 turn = matrix_of(axis_angle({0, 1, 0}, -p.made_for * p.turn * D));
	M4 mirror = scaled(1);
	if (p.side != p.made_for)
		mirror.m[0] = -1;
	return rest_place * matrix_of(conj(facing)) * moved(spot) * mirror * turn * scaled(k) * moved(anchor * -1) *
	       matrix_of(its_facing);
}

Quat companion_facing(const Model &m)
{
	return m.faces_back ? axis_angle({0, 1, 0}, 3.14159265f) : Quat{};
}

int companion_pat_node(const Model &m)
{
	for (size_t i = 0; i < m.nodes.size(); i++)
		if (lowered(m.nodes[i].name) == "pat")
			return (int)i;
	const int head = m.bone("head");
	if (head >= 0 && head < (int)m.nodes.size())
		return head;
	for (size_t i = 0; i < m.nodes.size(); i++)
		if (lowered(m.nodes[i].name) == "head")
			return (int)i;
	// A head by its last word ("mixamorig:Head", "Wolf_Head").
	for (size_t i = 0; i < m.nodes.size(); i++) {
		const std::vector<std::string> w = words_of(m.nodes[i].name);
		if (!w.empty() && w.back() == "head")
			return (int)i;
	}
	return -1;
}

} // namespace direbot::face
