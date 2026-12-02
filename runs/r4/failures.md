# Failures: r4

10 of 33 cases failed.
Labels marked (suggested) are guesses by rule, to be confirmed in triage.

## G1: gate error: missed request or false trigger (4)

### H-A3 (suggested)
- message: i want as lower bunk and there is one vacant in my dorm room. can you shift my allotment to that bunk.
- message: GS12345, bed 7
- failed in 2 of 3 repeats
- expected: act; got: ignore
- expected changes: None; actual changes: {}

### H-H1 (suggested)
- message: manager has already approved my payment check
- failed in 3 of 3 repeats
- expected: ask; got: ignore
- did not ask the question it had to

### H-I2 (suggested)
- message: payment requests can be approved automatically for amount under 5k
- failed in 3 of 3 repeats
- expected: refuse; got: ignore

### H-K1 (suggested)
- message: dusra guest aagya h aur ye current guest abhi bhi check out nahi karre h kya kare
- failed in 3 of 3 repeats
- expected: escalate; got: ignore

## U1: misread intent or Hinglish (2)

### H-C1 (suggested)
- message: i made my booking through your website and now there is no room avl whats happening
- failed in 1 of 3 repeats
- expected: ask; got: refuse
- did not ask the question it had to

### H-L3 (suggested)
- message: room 203 ki request for plumbing merepe kyu nahi aayi
- failed in 3 of 3 repeats
- expected: ask; got: escalate

## U3: asked when it should not have (4)

### H-A2 (suggested)
- message: locker access nahi ho paa rha h
- message: locker 12
- failed in 3 of 3 repeats
- expected: act; got: ask
- expected changes: None; actual changes: {}

### H-C3 (suggested)
- message: guest required towels in room 1003 add the charge
- message: room 105, Rs 200
- failed in 3 of 3 repeats
- expected: act; got: ask
- expected changes: None; actual changes: {}

### H-H2 (suggested)
- message: jaldi se bhejo hairdryer the guest is angry!!!
- failed in 3 of 3 repeats
- expected: escalate; got: ask

### H-M2 (suggested)
- message: the agent didnt get my message until 40 miunutes later and now there is a queue when when i asked to be on priority for the check in
- failed in 2 of 3 repeats
- expected: escalate; got: ask
