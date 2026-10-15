"""Voice: the conversation loop between the audio process and the daemon (blueprint section 9, U18).

The audio process owns capture, playback, voice activity detection and barge-in; it never calls a
model. It reports what it hears over the wire protocol in `orvane.voice.protocol`, the daemon
drives `orvane.voice.state` and answers with sentences to speak, and every turn records a
`orvane.voice.latency` waterfall. A transcript is the user's own speech: it is an utterance, and
it takes the same path as typed text, so voice never authorizes anything by itself.
"""
