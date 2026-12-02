# homebrew-divan

Homebrew tap for [divan](https://github.com/tnunamak/divan), which searches and writes markdown knowledge-base repos from one command.

```
brew tap tnunamak/divan
brew trust --formula tnunamak/divan/divan
brew install tnunamak/divan/divan
```

Homebrew asks you to trust a formula from a third-party tap before it installs it; the `brew trust` line does that for this one formula only.

The formula in `Formula/divan.rb` is generated from each divan release; do not edit it by hand.
