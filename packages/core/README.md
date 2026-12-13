# unship

Unship proves which code is dead, retires it safely, and shows that nothing broke.

It joins real usage (recorded requests and runtime calls) with a static reference graph
and a policy file, proposes only code with no evidence of use, disables it behind a
tombstone first, and replays recorded traffic to prove that behaviour did not change.

> Status: early development. The API and the evidence format will change before 1.0.

Source and documentation: https://github.com/imshivamb/unship

License: MIT
