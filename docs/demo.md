# The three-minute video

Screen recording only, no camera. Everything on screen is the live site:
http://warmcheck-web-021461613547.s3-website.ap-south-1.amazonaws.com/

Every time below was measured on the real deployment on 19 December, by running the same
clicks and reading the state back. Narration is 418 words, about three minutes of speech.

## Shot list

| # | On screen | Page or control | Real time | Cut in the edit |
| --- | --- | --- | --- | --- |
| 1 | child screen, cold night, the sentence big | `index.html?parent=amma` | 1.9 s to load | no |
| 2 | same screen, sentence then the two chips then the week line | scroll, no click | static | no |
| 3 | the panel opens under the sentence | "How this sentence was made" | instant | no |
| 4 | 6am job runs, status line reports the provider | "Run the 6am job now" | 12.2 s | yes, keep 4 s at 2x and hold on the status line |
| 5 | parent screen, Lakshmi, one button | `parent.html?parent=amma` | 2.2 s to load | no |
| 6 | Kannan presses the button, timestamp appears | `parent.html?parent=thatha`, "I'm warm" | 0.8 s | no |
| 7 | the say-it control listens, then shows what it heard | "say it instead", real microphone | 9.2 s | yes, keep 2 s, talk over the rest |
| 8 | reset, then the 10pm escalation lands | "Reset today", "Run the 10pm escalation now" | 6.1 s | yes, keep 2 s and hold on the banner |
| 9 | parent screen with the first voice card, press Play | `parent.html?parent=amma` | instant | no |
| 10 | the midnight check lands | "Run the midnight check now" | 8.1 s | yes, keep 2 s and hold on the second banner |
| 11 | parent screen with the second voice card, press Play | `parent.html?parent=amma` | instant | no |
| 12 | the quiet screen, no sentence | `index.html?parent=dida` | 1.9 s to load | no |
| 13 | CloudWatch dashboard, then the X-Ray trace of the escalation | console | 5 s | optional |

Timeline: 0:00 shot 1, 0:12 shots 2 and 3, 0:32 shot 4, 0:55 shots 5 and 6, 1:15 shot 7,
1:32 shots 8 and 9, 2:05 shots 10 and 11, 2:28 shot 12, 2:50 shot 13.

## Narration, 418 words

I built this for my mother. She lives in Shimla, I live in Chennai, and every winter I ask her
the same question: is your room warm tonight. Every winter she says it's fine. For someone with
COPD that is not good enough: the guidance is eighteen degrees, and she will never tell me she
is cold.

Warmcheck sends me one sentence a day, at six in the morning. No dashboard, nothing to open.
Here it is. It says her room is estimated at one point six degrees on Wednesday, and it picked
Wednesday, not tonight, because Wednesday is the coldest night of the next seven.

Estimated is the important word. There is no sensor in her room. That number is the forecast
low outside, plus five degrees of thermal base, plus her floor, plus her insulation, plus five
degrees because there is no heater. The screen prints that arithmetic, and it says estimated,
not measured, on every screen that shows a temperature.

That is also why the number moves in the next two messages. The six in the morning sentence is
about Wednesday, because Wednesday is the night that matters this week. The ladder is about
tonight, because tonight is the night she is actually in.

Let me run the six in the morning job again. This is the same Lambda EventBridge calls at six.
It pulls the forecast for the whole week, models the room for each night, and asks Amazon
Bedrock for one sentence. Then it records which path wrote it, so I can never mistake a
template for a model.

Now her phone. One button, in her language, because the language comes from her city. Tamil in
Ooty, Bengali in Kolkata. She can tap it, or she can say it, and the recording goes to
Transcribe, and the word for warm presses the same button.

If she has not pressed by ten, this happens. Step Functions checks the table, finds nothing,
and sends me a sharper sentence. Her phone gets a voice reminder in her language.

At midnight, if there is still nothing, one more, a different one, and then it stops. Two
messages, not a stream.

Last thing. When nothing is wrong that week, it sends nothing at all. Here is the third parent,
in Kolkata. All seven nights are fine, so there is no sentence, no message, no notification. It
says there is nothing to do.

That is the whole product. One sentence when it matters, and silence when it does not.

## The two numbers, handled

The 6am sentence is about Wednesday, 1.6 °C. The ladder messages are about tonight, 7.5 °C.
That is deliberate: the morning sentence warns about the night that matters in the week ahead,
the ladder is about the night the parent is in right now. Narration paragraph four says it out
loud, so a viewer does not read it as a contradiction.

## Before you hit record

1. Reset all three parents, three clicks or `POST /api/demo/reset?parent=amma`, `thatha`, `dida`.
2. Press "Run the 6am job now" once so the sentence is from today, and read the footer before
   rolling: it says `Gemini …`, `Bedrock …` or `deterministic fallback`, and the narration must
   not claim a different one.
3. Check that the day is not quiet for Lakshmi. If her screen says "nothing to do tonight",
   there is no cold night to film and the shots above do not exist.
