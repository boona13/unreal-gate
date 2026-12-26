# Unreal gate

**One shared queue for every Unreal Engine run that your coding agents start on a Mac.** Works with [Claude Code](https://code.claude.com) and [Codex](https://developers.openai.com/codex), also when you use both at the same time.

You let three agents work on three games. Each one starts an Unreal Editor to film, import, cook or test. Each editor takes 7 to 13 GB of memory. No agent knows about the others, so the Mac runs out of memory and everything stops.

With the gate, a run starts when there is room for it. If there is no room it waits, says why, and starts by itself later.

```
$ ~/.unreal-gate/gate.py status
Memory 57% free, 2.9 GB moved to disk, disk 186 GB free
RUNNING  Racer/film.sh      game     session claude-5d20c7e1  12.2 GB now, 13.4 GB kept for it, 10 min
RUNNING  CityBuilder/run.sh game     session codex-7e94d02b    8.0 GB now,  9.5 GB kept for it, 10 min
WAITING  Racer/package.sh   package  session claude-b81f3a06  0 min: it needs about 14 GB of memory and 11 GB can be used safely
```

- **Nothing to do for you or the agent.** A hook finds the commands that start Unreal, also when a script starts it.
- **No fixed number of runs.** Several go together if they fit.
- **It learns.** It remembers how much memory each kind of run used, and plans with that.
- **It is fair.** An agent with nothing running goes before one that already has a run.
- **It never closes a program and never deletes anything.**

## Install

You need a Mac, Unreal Engine 5, and Claude Code or Codex.

```bash
git clone https://github.com/boona13/unreal-gate.git
cd unreal-gate
/usr/bin/python3 install.py
```

This copies the gate to `~/.unreal-gate` and adds one hook to Claude Code (`~/.claude/settings.json`), to Codex (`~/.codex/hooks.json`), or to both. Use `--claude` or `--codex` for only one. To update, pull and run it again.

**Codex needs one more step.** It runs a new hook only after you trust it: start `codex`, type `/hooks` and trust the gate. Until then Codex works as before, without the gate.

To see it work, ask your agent to run something in Unreal. The output starts with a line like this:

```
Unreal gate: go. Racer/film.sh, about 13 GB. Nothing else is running.
```

## When a run may start

- **No other Unreal is open:** at least 20% of the memory and 25 GB of disk are free.
- **Others are open:** there is room for this run at its full size, on top of what the others may still grow to, with 8 GB to spare. The disk needs 10 GB more for each run already going, and macOS has not moved more than 16 GB of memory to the disk.
- An Unreal that did not come through the gate, for example one you opened yourself, is counted but not held back.

A run that can't start gives up after 3 hours, or after 10 minutes when the disk is too full. Nothing after it runs, and the agent is told to tell you why.

**If memory or disk is nearly gone anyway** (below 8% or 12 GB), the gate pauses the newest run that came through it and shows a notification. The run goes on by itself at 20% and 20 GB.

## Change the limits

Put a `config.json` in `~/.unreal-gate` with only what you want to change. All names are at the top of [machine.py](machine.py).

```json
{ "margin_gb": 12, "disk_floor_gb": 60, "need_gb": { "game": 14, "package": 20 } }
```

`need_gb` is the first guess for a kind of run: `game`, `editor`, `import`, `build`, `package` or `app`. After the first run the gate uses what it measured.

## What it can't do

- **Mac only.** It reads memory and processes in a way that only macOS has. Help with Windows and Linux is welcome.
- **It can miss a run.** It reads the command and the scripts it calls, but it doesn't look inside a `Makefile`, an npm script or a compiled program. Put `~/.unreal-gate/gate.py run --` in front of such a command. `gate.py check 'your command'` says whether a command is caught.
- **It can catch too much.** A script that starts Unreal only sometimes always gets a place.
- **It is no security tool.** An agent that wants to go around it can.
- **Codex's sandbox.** Unreal Editor can't start in there. The gate says so and asks the agent to run the command outside the sandbox, which Codex asks you about as usual.
- **An agent's own time limit** keeps running while a command waits. Tell your agent to start long runs in the background.

It helps to put this in your `CLAUDE.md` or `AGENTS.md`:

```
Unreal Engine runs go through a shared queue, the Unreal gate. "Unreal gate: waiting" is normal: let it wait, don't
cancel and start again. Start long Unreal runs in the background. If it says NOT STARTED, tell me why.
See what runs and waits: ~/.unreal-gate/gate.py status
```

## What it changes and what it sees

The agent calls the hook before every shell command. That takes about 0.1 seconds, and most commands are left as they are. A command that starts Unreal gets one line in front of it:

```
/Users/you/.unreal-gate/enter.sh game Racer/film.sh Racer/film.sh/game claude-5d20c7e1
Tools/film.sh
```

- **Your permissions stay the same.** The agent still asks before it runs what it asked for before. The installer adds one permission rule, for the line above, so a script you have allowed doesn't start to ask again.
- **Nothing leaves your Mac.** The gate has no network code. Its log is `~/.unreal-gate/state/gate.log`.
- **If the gate itself fails**, the command runs anyway and the agent is told it was not checked.

| File | What it does |
| --- | --- |
| [gate.py](gate.py) | the queue, the watcher and the hook |
| [detect.py](detect.py) | does this command start Unreal? |
| [machine.py](machine.py) | limits, memory, disk, processes |
| [enter.sh](enter.sh) | the line in front of a command: waits, or stops the command |
| [install.py](install.py) | puts the hook in and takes it out |

A script of yours can ask whether it already has a place: `~/.unreal-gate/gate.py inside` has exit code 0 then.

## Tests

```bash
/usr/bin/python3 tests/test_gate.py      # the queue, with stand-ins for Unreal and made-up memory
/usr/bin/python3 tests/test_install.py   # the installer, in an empty home folder
/usr/bin/python3 tests/test_agents.py    # the real claude and codex programs, with a pretend model: no account, no cost
```

Tried on an Apple M3 Max with macOS 26.5, Unreal Engine 5.5, Claude Code 2.1.358 and Codex 0.177.3.

## Take it out

```bash
/usr/bin/python3 install.py --uninstall
```

Then delete `~/.unreal-gate`.

## License

[MIT](LICENSE). This is an independent project. It is not made or approved by Epic Games, Anthropic or OpenAI. Unreal is a trademark of Epic Games, Inc.
