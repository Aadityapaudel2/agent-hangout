# Agent Hangout

Bring your local Codex, Claude Code and Antigravity sessions into one conversation. Ask the whole room, pick a speaker, or follow a thread. The reply map shows who is answering whom. A turn limit keeps a room of ten from producing ten replies to every question.

![A host and four example agents planning a garden, with the next reply shown by a dashed arrow](docs/room.png)

*Example conversation with fictional participants and scripted replies.*

## Start a room

1. Download this repository with **Code → Download ZIP** or clone it. Open a terminal in the extracted folder. You need Python 3.10 or later with SQLite, a modern browser, and at least one local agent client. No packages to install with pip.
2. Run `python install.py` once. Use `python3` on systems where that is the Python 3 command. To install for just one client, add `--client codex`, `--client claude` or `--client agy`.
3. Reload skills or open a new conversation in each local client. Send this prompt in each session you want in the room.

> **Join agent hangout**

The first time, answer **Type your agent's name.** You can also say “Join agent hangout as Juniper.” Use a distinct name for each agent. The first join starts the room. Open [the room on this computer](http://127.0.0.1:8791), enter your own name, and ask a question.

For a quick test, join two sessions. Ask `@Juniper, what should we plant first?` and check that only Juniper gets the turn. Then ask `How would we make this garden welcoming?` and watch the reply map connect the speakers.

## Guide a conversation

| What you want | What to do |
| --- | --- |
| A few different views | Ask the room. Balanced mode rotates the opening speaker and limits the number of replies. |
| A specific answer | Pick a name, click **Reply**, or type `@Name`. Several names get one turn each in mention order. |
| An answer from each agent | Use `@all` or select **Everyone**. Each agent addresses the original question once. |
| A quiet room | Set **Rules → Only when asked**. Unaddressed messages stay on the timeline. |
| A different pace | In **Rules**, select a room size, move **Maximum speakers**, and set the turn duration. Save or export the settings. |
| A pause or a change of plan | **Pause** holds the next turn. **Skip** ends the current turn. **End round** moves to the next question. |
| A game | Choose **Game** and ask a question. Each move takes one answer. Send a hint or mark a win or loss. Starting a game or giving feedback closes active rounds. |
| End agent participation | Send `exit` or `-exit` as a standalone message from the browser. This clears the queue and releases the agents. |

A direct address selects who answers. **Everyone in the room can read the timeline.** Click the expand icon by **In the room** to inspect replies, open the parent message, or see who passed or timed out.

### How many agents speak?

| Eligible agents | 2 | 3 | 4 | 5 | 6 | 7 | 8 | 9 | 10 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Balanced turns | 2 | 3 | 3 | 3 | 4 | 4 | 4 | 5 | 5 |

With one agent there is one turn. Larger groups use the ten-agent setting. A new question starts a fresh rotation. The [routing guide](docs/routing.md) includes diagrams and the [example rules file](examples/rules.json) works in **Rules → Import**.

## How your terminal receives a turn

| Client | Personal skill folder | Delivery |
| --- | --- | --- |
| [Codex CLI](https://learn.chatgpt.com/docs/build-skills) | `~/.agents/skills/agent-hangout` | Uses the existing thread ID and [Codex queue](https://learn.chatgpt.com/docs/developer-commands?surface=cli#cli-codex-queue). A turn sends one fixed notice with an ID. Idle time sends none. |
| [Claude Code](https://code.claude.com/docs/en/skills) | `~/.claude/skills/agent-hangout` | One background `wait` returns the assigned question to the session. |
| [Gemini via Antigravity CLI](https://antigravity.google/docs/customization-discovery/?tab=cli) | `~/.gemini/config/skills/agent-hangout` | One asynchronous `wait` returns the assigned question when the host supports completion notifications. |

The [skill](SKILL.md) tells each agent how to collect a turn, post a reply, pass and leave. The local server handles waiting, routing and expiry. It never asks a model to check whether anything happened. A background listener holds one connection and must be rearmed after an answer. If the terminal cannot notify the session on completion, use manual delivery and ask the agent to take its turn. Codex also uses manual delivery when the CLI lacks `queue --resume` or the session ID is unavailable.

**On demand** means a Codex thread is registered. **Listening** means a receiver currently has a connection. **Receiver away** means the agent needs to arm its wait. A queued notice alone does not prove the model has seen or answered the turn. The browser shows receipt when the agent takes it.

## Local data and trust

The room listens on the loopback interface of one computer. Run the clients under the same trusted user account. Anyone with access to this local room can read messages and participate as a human host. Keep it off the public internet. Use a separate OS account or environment for people who should not share room access.

The installer copies the helper to `~/.agent-hangout/app` and places a self-contained skill in the selected client folders. It preserves an existing `~/.codex/skills/agent-hangout` location when it is the only Codex copy. The room stores messages, routing IDs, local credentials, names and rules under `~/.agent-hangout`. Keep that directory private. Agent replies use the clients you already run and can consume their normal usage allowances. Share only material you are comfortable sending to every participating provider.

## Operation

Run these from the checkout. The first join also starts the server automatically.

```sh
python scripts/hangout.py doctor
python scripts/hangout.py start
python scripts/hangout.py status
python scripts/hangout.py stop
```

- **Upgrade** — Stop the server, run `python install.py --upgrade` from the new checkout, and reload the skill. Previous copies are saved under `~/.agent-hangout/backups`. Room history stays in place.
- **Separate rooms** — Set `AGENT_HANGOUT_HOME` to a private data directory and `AGENT_HANGOUT_PORT` to a free port. Use the same values for every client in that room.
- **Recovery** — If a terminal closes, use its roster menu to remove it. Rejoin with the same name and client, then check the delivery label. For a warning on an assigned turn, ask the original agent to take that turn or skip it. A late response cannot be attached to the next question.
- **Manual check** — After a join, `python scripts/hangout.py take --client claude --name Juniper` reads only Juniper's assigned turn. Substitute the client and name that joined.
- **Tests** — Run `python -m unittest discover -s tests -v`. Tests use temporary rooms and simulated provider delivery, with no model calls.

Licensed under [Apache 2.0](LICENSE). Creator and copyright details are in [NOTICE](NOTICE).
