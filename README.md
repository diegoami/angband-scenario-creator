# Angband Scenario Creator

Build native C Angband at pinned revisions, generate a synthetic save once, and
compare what the Borg observes or decides after loading those same bytes in
each build.

The scenario packages and bug-specific notes live in the separate
`angband-scenarios` repository. The runner accepts the path to a scenario
directory in any checkout.

## Run a comparison

Use Linux with Python 3.8+, Git, tar, flock, CMake 3.12+, Make or Ninja, and
a C toolchain. The default build uses X11 development headers and libraries
(Debian/Ubuntu package `libx11-dev`). A running display is only required for
interactive X11 play. For terminal play, use `--frontend gcu` with the ncurses
development package (`libncurses-dev`).

From the creator repository, with sibling `angband-scenarios` and
`neo-angband-tracker` checkouts:

```sh
git -C ../neo-angband-tracker fetch origin \
  task/flowkillhall-98 task/flowkillhall-98-evidence \
  task/lightmap-644 task/lightmap-644-evidence

python3 scenario.py run ../angband-scenarios/flowkillhall-98 --repo ../neo-angband-tracker \
  --out out/flowkillhall-98

python3 scenario.py run ../angband-scenarios/lightmap-644 --repo ../neo-angband-tracker \
  --out out/lightmap-644
```

Use a new path with `--out`, or omit it to allocate a temporary directory. The
runner exports each manifest commit into that directory, builds the game and
the two fixture programs against that revision's C objects and data, then
replays fresh copies of each save. Builds and fixture runs use the shared
`/tmp/angband-validation.lock`.

- `generated/save/` holds the original saves.
- `builds/<build>/game/` holds the playable game and its staged `lib/`.
- `logs/` holds configure, build, generation, and observer output.
- `result.json` records source pins, the Borg config, save and observer log
  SHA-256 hashes, the outcome of each check, and any byte-identical controls.
  An expected base assertion failure counts as a reproduction only when the
  load, behavioral checks, and expected assertion count agree.

## Play a case in different builds

```sh
python3 scenario.py play out/lightmap-644 base lure
python3 scenario.py play out/lightmap-644 fix lure
```

Each launch verifies the original save and Borg config hashes, stages a fresh
writable copy in `play/`, and starts the selected game from its `game/`
directory. The printed command shows the working directory and explicit
`-duser=...`, `-dsave=...`, and `-u<filename>` arguments. The launched
game can save back to that session's copy. Launch again for pristine state.

Dismiss the startup banner, press **Ctrl+Z**, confirm the Borg warning if
prompted, then press **z** for autoplay or **x** and enter a count for
single-stepping. On XWayland or WSLg, prefix the command with
`ANGBAND_X11_FONT=fixed` if the default bitmap font is unavailable.
On WSLg the X server only knows its built-in fonts; with `xfonts-base`
installed in the distro, give it the distro's bitmap fonts instead and
the defaults (`10x20`, `9x15`, `7x13`) work:

```sh
xset +fp /mnt/wslg/distro/usr/share/fonts/X11/misc && xset fp rehash
```

The setting lasts until WSL restarts; put the line in `~/.bashrc` to
keep it.

For a scripted startup, pass `--frontend test`. Angband's test frontend
clears the `-u` selection, so the script dismisses the banner and selects
the staged save via the menu:

```sh
printf 'verbose\nkey y\nkey down\nkey enter\nkey C-Z\nkey y\nkey x\nkey 1\nquit\n' |
  python3 scenario.py play out/lightmap-644 fix lure --frontend test
```

The fixture observers check specific choices or memory updates. Live play
adds normal scheduling and may take a different sequence of turns. See each
scenario's notes for the required position and observation sequence.

## Play the real game loop in an observer

A decision observer replays one Borg choice. To show what that choice
costs — a death, a lift-off — let the observer play: install the Borg
as autoplay does and drive the game's own command loop, the inner loop
of `play_game()` in `ui-game.c`. `recallpoison-661` mode `live-cure`
is the worked example (`saveplay.c`, `mode_live()`).

```c
/* after savefile_load(), on_new_level(), borg_init(),
 * borg_update() and borg_update_entrypoint(true) */
process_pref_file("pref.prf", false, false); /* digit keymaps: walking */
cmd_init();                   /* key-to-command table, else no key maps */
textui_input_init();          /* input hooks */
cmd_get_hook = textui_get_cmd;
player->upkeep->playing = true;
while (!player->is_dead && player->upkeep->playing
       && player->depth == start_depth && turn < LIMIT) {
    cmd_get_hook(CTX_GAME);   /* the Borg answers through inkey_hack */
    run_game_loop();          /* monsters, process_world every 10 ticks */
}
```

- Do not hand-roll the world. One player turn is about 10 game ticks
  and `process_world()` (poison, regeneration, timed effects, Recall)
  runs once per 10 ticks; a loop that calls it every tenth *player*
  decision makes timed damage ten times too slow.
- Without `cmd_init()` the game turn never advances: the Borg's keys
  map to no command and `run_game_loop()` returns at once.
- Without `pref.prf` the digit keys map to no walk command: the Borg
  attacks (through `+`) but cannot walk, and spins on zero-energy
  commands while it "flows" toward a target. Bound the loop by game
  `turn` as well as by command count.
- Print messages from an `EVENT_MESSAGE` handler; the message buffer
  wraps. `borg_note()` signals with a NULL text after `message_add()`,
  so read `message_str(0)` when the text is NULL.
- Nothing staged after load: anything the decision needs (a flee goal,
  a threat) must arise from the save itself. The arrival
  `borg_update()` resets goals, so a staged goal does not survive.
- Seed with `Rand_state_init()` before the loop; check determinism by
  running each build twice and comparing logs byte for byte.

## Record a Borg game in the real game

`record` builds the pinned revision with
[angband-recorder](https://github.com/diegoami/angband-recorder)'s hook
patch (under `OUT/recording/`), loads a fresh copy of a case's save in
the real `angband` binary on the test frontend, starts the Borg and
records the screens (`frames.jsonl`), messages and Borg notes
(`messages.jsonl`) and keys (`inputs.jsonl`):

```sh
python3 scenario.py record ../angband-scenarios/out/killpower-662-final base play-cross \
  --repo ../neo-angband-tracker --recorder ../angband-recorder
../angband-recorder/target/release/angband-recorder view TAKE/rec FRAME
```

- **The save carries the RNG state.** A game loaded from a save plays
  the same way every time, and not the way an observer that seeds its
  own loop plays it. To record a given outcome in the real game,
  reseed in the generator just before saving and sweep that seed
  (`killpower-662` mode `play-cross`, `KP_SAVE_SEED`). Retrying takes
  of one save does not help: every take is the same game.
- The scripted keys (`RECORD_KEYS`): one key for the splash, `down` and
  `enter` to pick the save (entry 0 is "New game"), two Escapes, Ctrl+Z,
  `enter` for each of the two `-more-` warnings, `y`, then `z`.
- The test frontend reads one stdin line per input poll. The Borg polls
  for a keypress between moves, so the keys are followed by `noop`
  lines; a real key would stop the Borg, and end-of-input hangs the
  game.
- A take stops when a message matches `--until` (default: death or the
  Recall lift-off). Angband catches SIGTERM, so the take runs in its own
  process group and the group is killed; a stopped take can be viewed
  but not `replay --verify`'d.
- The recorder patch targets 4.2.6 and applies cleanly to current
  master. Configure in a fresh build directory: a CMake tree that has
  been moved compiles `main.c` with an empty module list.

## Author a scenario

1. Start with a tracker issue and choose exact C commits for the base and
   candidate fix. Include any intermediate build that answers a review
   question. Check that each revision accepts the same save and data schema
   before comparing behavior. Keep scenarios with incompatible schemas in
   separate manifests.
2. Copy the closest example directory in `angband-scenarios`. In
   `savegen.c`, seed the setup and create the smallest player, gear, map,
   and monster state that distinguishes the bug. Prepare the player's known
   cave and visibility as needed, then
   write the save with `savefile_save()`. Add a control that changes the
   condition responsible for the defect.
3. In `saveplay.c`, load through `savefile_load()`, apply the game's
   post-load level and view setup, then let the Borg observe through
   `borg_update()`. Drive only the turns needed to expose the defect.
   Log a `LOADED` line and stable observations such as an action key, a
   remembered monster, or danger. Use the save's filename in comparable
   logs because each observer has its own profile path. Both C programs use
   the native single-test harness and receive `SCENARIO_PROFILE`, `SCENARIO_MODE`, and
   `SCENARIO_SAVE` from the runner. The save lives at
   `$SCENARIO_PROFILE/save/$SCENARIO_SAVE`.
4. Fill in `scenario.json`. Set `builds` to label-to-full-SHA mappings,
   `generator` to the build that writes the saves, and `borg_config` to a
   pinned `commit:path` in the source Git repository. Each entry in `cases`
   names a unique `save` and gives an `expect` entry per build. Set
   `passed` to the expected native assertion count (0 or 1) and `matches`
   to regular expressions for the required behavior. Add
   `[first_build, second_build, case]` entries to `identical_logs` when
   the raw logs should match exactly.
5. Run the full matrix. Inspect the base, fix and control logs. Record the
   live-play steps and evidence limits beside the fixture, and link the
   receipt to the tracker issue.
