# Audio Pong: eyes-free, hands-free player

Play pong blindfolded with your hands off the keyboard. **Wear headphones.** You say "up" or "down" to move the paddle one step at a time, whistle for the big paddle, and say short commands for everything else. The game tells you everything through stereo sound and speech.

## Install

```
python3 -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -r requirements.txt
```

The first run downloads the small offline English speech model for Vosk (~40 MB, cached in `~/.cache/vosk`). After that it needs no internet, so run the player once before the demo while you're online. Speech output uses the OS voice: `say` on macOS, System.Speech on Windows, espeak or pyttsx3 on Linux.

## Run

```
python pong-audio-host-do-not-edit.py      # terminal 1: host
python pong-audio-player.py p1             # terminal 2: you (left paddle)
python pong-ai-opponent.py                 # terminal 3: AI opponent as p2 (optional)
```

To play across computers: `python pong-audio-player.py p2 --host_ip A.A.A.A --player_ip B.B.B.B` (the AI takes the same flags).

The host's own window looks small on Retina Macs. `python pong-host-large.py` runs the unmodified host file in a bigger, resizable window (about 85% of the screen by default). Use `--scale 1.5` to choose the size or `--fullscreen` for full screen. Other flags are passed through to the host, e.g. `--host_ip A.A.A.A`. While the game window has focus, key presses go to the game (space starts and pauses), so keep your hands off the keyboard.

Options:
- `--step`: how far the paddle moves per "up" or "down", in px (default 50; the field is 450 px tall, so 9 steps go edge to edge).
- `--speakers`: for playing without headphones. Ignores commands while the game is talking, halves the game volume, and removes the game's own tones from the mic before recognition (see Known limitations).
- `--input_device` and `--output_device`: pick audio devices.
- `--debug`: print mic volume, whistle detection, and what the speech recognizer heard.

## How to play

New here? Say **"tutorial"** in the menu (the welcome message suggests it).

1. Say **"practice"** to warm up (see below).
2. Say **"easy"**, **"hard"** or **"insane"** to pick the level, and **"hi"** to tell your opponent you're ready.
3. Say **"play"**. You hear "Game on, level easy. Say up or down."
4. Each **"up"** or **"down"** moves the paddle one step of 50 px with a quick glide (about 0.06 s), then it stops by itself. Say it again for more steps: "up up up" is 3 steps, and each word is acted on as soon as the recognizer hears it. **"stop"** halts the paddle mid-glide (rarely needed). At the edge, "up" or "down" plays a low bump instead of moving. Each word plays a short cue: a rising two-note blip for up, a falling one for down, a single blip for stop.
5. Your paddle has its own tone, which goes higher as the paddle goes up. The ball is a tone on the same scale, so **to meet the ball, move until your paddle tone matches the ball's note.** When they're lined up, the two blend into one note.

### Voice commands

| Say | In menu | In game |
|---|---|---|
| play | start the game | |
| pause / menu | repeat menu options | pause and go back to the menu |
| easy / hard / insane | set the level | |
| level | current level | same |
| hi | send "hi" to your opponent | same |
| power / big (or **whistle**) | | use the big paddle if you have it |
| score | current score | same |
| up / down / stop | | move the paddle one step up, one step down, halt it mid-glide |
| where | | where your paddle, the opponent's paddle and the ball are (top / high / middle / low / bottom, left / right) |
| status | who you are, state, level, score, power-ups | same |
| help | list commands | list in-game controls |
| practice | start practice mode; say it again (or "pause") to stop | |
| tutorial | guided tour of the sounds; say it again (or "pause") to stop | |
| opponent | | turn the opponent's paddle sound on or off |
| louder / quieter | game sound volume | same |

Each recognized command plays a short click so you know it was heard (movement words play their own cue instead). Each mode only listens for its own words, and the rest are ignored. During a rally that means a level word can't be heard at all, and nothing interrupts you with "you can't do that now". "stop" only stops the paddle; to pause the game, say "pause".

**Say each command on its own, with a short pause before it.** A command inside a sentence is ignored on purpose (see Microphone processing). Movement words are the exception: they act as soon as they're heard, so say them crisply.

### Level

The host announces the level only when it changes, so a player started after the level was set doesn't know it. In that case the player works out the level from the ball's speed within about 0.2 s of play (easy, hard and insane move about 2.8, 3.4 and 5.7 px per frame horizontally) and announces it. Until then, "level" says it doesn't know yet.

### Tutorial

Say "tutorial" in the menu. It plays each sound with a spoken label. First it introduces your paddle ("Each up or down moves it one step, about a ninth of the screen. Say stop to halt it.") and gives you about 10 s to try it with your paddle tone playing. Then it plays the ball tone rising, moving left to right, approaching (louder, faster ticks) and moving away, followed by wall bounces, your hit, the opponent's hit, point won and lost, power-up, and frozen. Then it asks you to whistle and confirms it heard it, and ends with a summary of the commands, including up, down and stop. Say "pause" or "tutorial" to stop it.

### Practice mode

Say "practice" in the menu. You get 10 target notes, one at a time, each as a ball tone in the center. Every target is a whole number of steps away from your paddle, so it can always be reached. Say up or down to step your paddle tone onto the target: the paddle must stay within ±25 px of it for 0.3 s. A rising two-note chime means you matched it. If 10 s pass without a match, you hear a low tone and the next target starts. At the end it tells you how many you matched and your average time. It trains the skill the game depends on, counting steps to a note by ear, without a moving ball, and every target is logged (see below).

## What you hear (game state to sound)

| Game state | Sound |
|---|---|
| Ball height | Pitch of the ball tone: 220 Hz at the bottom of the field to 880 Hz at the top (two octaves) |
| Ball left/right | Stereo pan of the ball tone |
| Ball coming toward you | Ball tone gets louder and ticks faster the closer it gets, like a parking sensor |
| Ball going away | Quiet steady tone with no ticks |
| Your paddle height | Soft flute-like tone at your paddle's pitch on the same scale, on your side. It blends with the ball tone when you're lined up and beats or clashes when you're off |
| Your paddle moving / stopping | Rising two-note blip (up), falling blip (down), single blip (stop). A low bump instead of a step when the paddle is already at the edge |
| Lined up | While the ball is coming toward you, a quick double tick plays the moment the ball's height is inside your paddle, and your paddle tone gets louder for as long as it stays lined up. This reports the current positions only; it never predicts where the ball will go |
| Top/bottom wall bounce | High click (top) or low click (bottom), panned to where it happened |
| Paddle hit | `hit.wav` on your side for your hits, a low thud on the other side for theirs |
| Point won / lost | Rising arpeggio / falling buzz, then the score is spoken ("You lead 3 to 2") |
| Power-ups | Spoken: "You are frozen", "Big paddle ready, whistle to use it", "Opponent's paddle is big", "Power up over". A sparkle sound means a power-up is good for you, a falling tone means bad. Your paddle tone wobbles while you're frozen |
| Opponent's paddle height | While the ball is heading to the opponent, a quiet hollow tone with a slow tremolo plays on their side, at their paddle's pitch on the same scale. You can hear whether they're lined up. It goes silent when the ball comes back to you, so it never competes with the tones you need. Say "opponent" to toggle it |
| Opponent says hi | Chime and "Your opponent says hi. They are ready." |
| Menu, level, pause, start | Spoken |

There's no automation. The player is never told where the ball will land: it only hears where the ball is *now* and which way it's heading. You have to predict the path from the pitch glide and the bounce clicks and move ahead of it. On easy the ball's height changes by about 170 px/s, each step moves the paddle 50 px, and the paddle's catch zone is ±25 px. Hard and insane need you to anticipate more (see Known limitations).

## Microphone processing (input)

- **Speech to paddle:** "up", "down" and "stop" act on the recognizer's partial (in-progress) result, without waiting for the end of the utterance. From the start of the word to recognition takes about 0.5 s. Each "up" or "down" adds one step to where the paddle is heading, so several quick words add up. A movement word also needs at least 80 ms of sound in the mic in the last 0.6 s.
- **Whistle to big paddle:** a narrow spectral peak between 0.9 and 4 kHz held for about 130 ms.
- **Speech for commands:** Vosk runs offline with a grammar limited to the command words, which makes it fast and accurate. Each mode has its own word list:
  - game: up, down, stop and the in-game commands (pause, menu, power, big, where, score, level, status, hi, opponent, louder, quieter, help). Menu words like "hard" aren't in the list, so they can't be confused with "up";
  - practice and tutorial: up, down, stop, practice, tutorial, pause, play, louder, quieter;
  - menu: every command except the movement words.

  A word other than up/down/stop only counts as a command if all of these hold:
  - confidence is at least 0.85;
  - it's said on its own: any other word within 0.4 s, or two command words in one utterance, cancels it, so "the level is insane" does nothing;
  - in the menu, there was about a second of quiet right before it, so a sentence with a pause before the last word ("my guess is ... hard") still doesn't count;
  - the mic actually heard sound during the word. The recognizer forces out a word roughly every 20 s even in silence (in testing it was always "hi"); these are discarded;
  - the current mode accepts it. Game: pause, power, where, score, level, status, hi, opponent, louder, quieter, help. Practice: practice, play, pause, louder, quieter. Tutorial: tutorial, pause, louder, quieter.
- **Recognition test:** with synthetic voices, "down" and "stop" were recognized for 9 of 9 voices and "up" for 7 of 9. "up" is the weakest word for the small offline model, so say it crisply. In a 60 s simulated game, 156 of 159 spoken movement words were recognized.
- **Noise gate:** learns the room's level over the first second (20th percentile of the volume), then drops quickly if the room gets quieter and rises slowly if it gets louder. Or set it with `--gate`.

## Design decisions

- **Input and output share one scale.** The ball and your paddle are tones on the same pitch-to-height scale (220–880 Hz, high = top). The output tells you exactly which way to move: if the ball's note is above your paddle tone, say "up"; when they blend into one note, you're there. Input and output are designed as one loop, not two separate channels.
- **Step mode.** Each "up" or "down" moves the paddle one 50 px step and then it stops by itself. Because the paddle catches the ball within ±25 px of its center, 50 px steps can reach any ball height. Continuous movement ("keeps moving until stop") was tested and dropped: about 1 s from hearing a mismatch to the paddle reacting made it overshoot (2 returns in 26 attempts in simulation).
- **Separate word lists per mode.** In a game only movement words and in-game commands are listened for, so menu words like "hard" can't be confused with "up". In the menu, movement words aren't listened for.
- **Whistle is a separate channel.** Whistling (0.9–4 kHz) triggers the big paddle without needing a word.
- **Speech output only for rare events.** Continuous game state is non-speech audio, so nothing has to be read out during a rally.
- **Commands get confirmed.** Every recognized command plays a short click, and every movement word plays its own cue.
- **Stray sounds and sentences can't trigger commands.** Recognition limited to a few words tends to match any sound to the closest word, and in silence the recognizer still forces out a "hi" every 20 s or so. Several layers stop this (see Microphone processing): a high confidence threshold, commands must be said alone (and after a pause outside a game), the mic must hear sound during the word, and each mode listens only for its own words. Tip: pause briefly before a command and say it as a single word.
- **Measure, don't guess.** Every session is logged, so the design can be judged on data (see below).

## Logging and analysis

Every run writes `logs/p1-<date>-<time>.csv` (one row per event: returns, misses, opponent returns, points, power-ups, commands, movement words and practice targets). For each "move" event the word is in the detail column. Each row has the level, score, your paddle height, the ball's height, the ball-to-paddle-center distance in px, rally length and time.

```
python analyze-logs.py                 # all logs in logs/
python analyze-logs.py logs/p1-*.csv   # or specific files
```

For each level it prints:
- the return rate, as mean ± SD over blocks of 10 attempts;
- the ball-to-paddle-center distance on returns and on misses, mean ± SD;
- rally length, mean ± SD.

For practice it prints the match rate and time to match, mean ± SD. It writes `logs/summary.csv` and `logs/summary.png`, a bar chart with SD error bars and the paddle catch zone (±25 px) marked.

## Known limitations

- **Headphones are required.** On speakers the mic can hear the game's own speech and sounds and mistake them for commands. `--speakers` ignores commands while the game is talking, but headphones are still the reliable option. In an offline test that mixed game tones into recorded move words, recognition fell from 24/27 words with no bleed to 20/27 when the tones were 10% as loud as the voice, and 15/27 at 50%. To fix this, `--speakers` filters the mic: the player knows exactly which pitches it is playing (ball, your paddle and the opponent's paddle, with their harmonics), so every 16 ms it takes an FFT of the mic signal, zeroes the bands around those pitches and rebuilds the signal before the noise gate, whistle detector and recognizer see it. In the same offline test with the game tones as loud as the voice, recognition went from 11/27 words without the filter to 23/27 with it (22/27 for clean speech). Short sound effects and the game's speech are not filtered: speech is handled by ignoring commands while the game talks. Keep the laptop volume moderate and speak toward the mic. Test with `--debug`: nothing should be recognized while you're silent.
- **Speed.** Spoken commands take about 0.5 s to be recognized, plus your own reaction time, so plan ahead: count the steps from the pitch difference (each step changes your paddle tone by about 2.7 semitones, on the 220–880 Hz scale) and say them early. On hard and insane this is demanding. This is intended: the interface never predicts the ball for you.
- **Word clarity.** Words are recognized best when said crisply. "up" is the weakest of the three (7 of 9 test voices).

## Opponent AI (`pong-ai-opponent.py`)

A computer opponent to practice against. It tracks the ball with a capped paddle speed, a reaction delay and a random aiming error, so it can be beaten. Set its strength with `--skill easy|medium|hard` (default medium). It never starts or pauses the game, answers "hi" with "hi", and uses its big paddle when it gets one.

## Files

- `pong-audio-player.py`: the audio player (this project)
- `pong-ai-opponent.py`: the practice opponent
- `pong-host-large.py`: runs the unmodified host in a larger, resizable window
- `analyze-logs.py`: summary statistics and plots from the logs (`logs/` is created on first run)
- `pong-audio-host-do-not-edit.py`, `white_square.png`, `hit.wav`, `requirements-host.txt`: from the course template, unchanged
