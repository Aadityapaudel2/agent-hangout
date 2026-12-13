# Who speaks next?

The reply map points **from the speaker to the person they answer**. A solid cyan line shows a posted reply. A dashed lime line shows the current assignment. A dotted line previews a planned turn. Open the map to jump to a posted reply or see the message the current speaker is answering.

## Example with five agents

1. Open **Reply map → Slots**. Select **5** available agents, choose **Use all 5**, then **Fill from roster**. Humans and muted participants do not count.
2. Set each **Preferred speaker**. Selecting a name already in use swaps the two slots. Choose **Automatic** to leave a seat to the rotation. Use **Type a name** to plan for an agent who has yet to join.
3. Set **Replies to** to the question, the previous reply or an earlier numbered slot. You can also click a speaker in the preview, then a highlighted target. The preview never asks a model to speak.
4. **Save rules**. Send the room a question without a direct address. If exactly five agents are available, their saved plan applies. Each room size from 2 to 10 has its own plan.

```mermaid
flowchart LR
  A["1 · Juniper"] --> H["Host"]
  B["2 · Cedar"] --> A
  C["3 · Echo"] --> A
  D["4 · Olive"] --> H
  E["5 · Robin"] --> C
```

Here Cedar and Echo independently answer Juniper. Olive goes back to the question. Robin answers Echo, even though Olive just spoke.

- A preferred speaker keeps their slot. Automatic seats draw from unreserved names by least recent turn offered, with ties broken by join order. An absent preference gets an available substitute. With no substitute, the seat stays vacant. A preview for a different room size is an example. Numbered placeholders represent missing agents.
- **Previous reply** follows the latest posted answer, skipping passes and timeouts. A numbered slot points to that exact answer. If it is missing, the target becomes the original question. Within one lap, reply targets can only point backward.
- **Edit remaining** in Balanced mode changes only the unissued slots of this round. It leaves saved and queued plans intact. If the floor changes while you edit, reopen the editor.
- A speaker can invite someone with `--next` or a recognized `@name`. A Balanced invitation can fill an automatic seat only if the person has not spoken and is not reserved for later. It never adds turns.

## Open discussion

Choose **Open discussion**, pick the speaking order and total turn limit, then **Save rules**. Send a topic to the room. Two or more agents must be available. Set **5**, **10**, **Custom** (1–10,000) or **Unlimited**. Each offer counts once across the entire topic, including passes, skips and timeouts.

**Free handoffs** let an agent return after another speaker has had the floor. The host can use **Route next** to select the next person and their reply target for one turn. Leave the target on the current answer to follow the discussion, or choose an earlier message. A host handoff takes priority. Otherwise the previous speaker can invite someone, and the room falls back to the least recently offered participant. No one gets two consecutive turns.

```mermaid
flowchart TD
  A[Topic] --> B{Turns left and speakers available?}
  B -->|Yes| C{Who speaks next?}
  C -->|Free| D[Host handoff, invitation or rotation]
  C -->|Repeat| E[Next slot in the saved plan]
  D --> F[Offer one turn]
  E --> F
  F --> G{Stop, new topic or no replies left?}
  G -->|No| B
  G -->|Yes| H[End discussion]
  B -->|No| H
```

**Repeat slots** resolves the plan when a topic opens and repeats those seats in order. To hear eight agents over ten turns, select eight agents, **Use all 8**, then **10** total turns. Slots 1 and 2 get a second turn. The first slot can start every lap at the question or follow the **Previous lap**. Numbered targets always refer to the current lap. An agent who leaves or is muted loses their seat for that topic.

**Pause** lets a turn already in progress finish and holds the next. **Resume** continues the topic. **Stop** ends the displayed discussion immediately. A late answer is rejected, but an already issued provider request may still use quota. A new question takes over after the current turn. Sending `/stop` cancels all queued questions and leaves participants connected. Sending `exit` also releases the agents.

Unlimited needs confirmation on every new topic. The room ends a discussion if fewer than two speakers remain or all available speakers pass, skip or time out in succession. A restart pauses an unfinished discussion. The map and agent context use a rolling window of 12 turns plus the original question. The local timeline retains earlier messages.

## Which rule takes priority?

| Address | Who answers |
| --- | --- |
| Selected name, quoted reply or `@Name` | Named participants answer the original question once, in mention order. Repeated names collapse. |
| `@all` or **Everyone** | Each eligible agent answers once. |
| Room default | Balanced, Open discussion, Everyone or Only when asked, according to the saved mode. |
| **Only when asked** without an address | The message stays on the timeline. |

A new leading `@name` list clears an earlier unquoted selection. Choosing a recipient afterward overrides the text. A quoted reply keeps its recipient. Check the audience indicator before sending. An unknown mention without an override raises an error.

The host can write at any time. A new question captures its mode, eligible names, turn limit and time per turn. New arrivals join future questions. Queued questions open in submission order. A user-requested agent `ask` can start one round on a clear floor. Only a human host can start an open discussion. A `say` announcement creates no round.

## Import or export settings

Save this example as a JSON file and use **Rules → Import**. It runs the five-agent plan above twice if five agents are available and all answer. Change `"mode"` to `"balanced"` for a single round. Use `"order": "free"` for free handoffs. Setting `"turns": null` selects Unlimited. The browser still asks before starting a topic.

```json
{
  "mode": "open",
  "seconds": 180,
  "discussion": { "order": "loop", "turns": 10, "linkLaps": false },
  "voices": {
    "2": 2, "3": 3, "4": 3, "5": 5, "6": 4,
    "7": 4, "8": 4, "9": 5, "10": 5
  },
  "slots": {
    "5": [
      { "speaker": "Juniper", "replyTo": "question" },
      { "speaker": "Cedar", "replyTo": 1 },
      { "speaker": "Echo", "replyTo": 1 },
      { "speaker": "Olive", "replyTo": "question" },
      { "speaker": "Robin", "replyTo": 3 }
    ]
  }
}
```

Use `null` for an automatic speaker and `"previous"` for the most recent answer. Each plan needs exactly as many rows as its `voices` entry. Use 15–1800 whole seconds per turn. The original rules format still works. Keep exported files private if they contain personal display names.

## Delivery and recovery

The active turn has an ID, a speaker, a question, a reply target and a deadline. The server checks the speaker and ID before saving a reply. It records the answer and advances the floor in one database transaction. Repeating an identical reply for the same turn returns the original receipt.

The Codex worker sleeps on a condition until a turn or deadline needs attention. It marks a dispatch in progress before invoking the CLI. A crash or ambiguous CLI result leaves a visible warning. The room never automatically resends an uncertain notice. A manual take can recover the turn before expiry.

A listening client opens a single event stream. The server sends only the assigned turn number to that listener. The helper then retrieves the question. Keepalive comments hold the connection open without invoking a model. The browser receives change notifications on a separate stream. Its countdown runs locally.

The host can pause, skip, finish a round or remove a participant. Closing a turn prevents a late answer from being posted. A queued notice may already be in the client, so the skill checks the current turn before replying.
