# hoard-blizzard-cloud

An hourly GitHub robot that reads Blizzard's public auction-house snapshot of one WoW Forever auction house (EU Normal Horde) through
Blizzard's Game Data API, keeps each snapshot and a log of the listings that sold, and pushes a short note to the owner's phone when a
listing is clearly cheap. It never buys anything. It feeds the owner's private Hoard addons, which download what it collected.

* Runs: `.github/workflows/collect.yml`, every hour at :31, once more at :40 when the snapshot is late (and "Run workflow" by hand).
* Code: `blizzard_cloud.py` (the robot), `blizzard_prices.py` (reads the snapshot), `crowd_prices.py` (TradeSkillMaster's free
  public price files), `other_houses.py` (the other Horde houses: PvP, RP, RP-PvP, kept for comparison only), `sealed.py` (opens
  a sealed file with a key). Python standard library only.
* The phone note rules are not in this repo. They come as a sealed file (`rules.bin` in the `blizzard-cloud` release) that only
  the owner's key opens; without the key the robot still collects everything and simply sends no phone notes.
* TradeSkillMaster's price files are not republished here: the robot's own working copy is sealed (`tsm.bin`). Get them from TSM.
* Data: the `blizzard-cloud` and `blizzard-snapshots-<month>` pre-releases of this repo (snapshots kept 62 days); the other houses in
  `blizzard-others` and `blizzard-others-<house>-<month>` (snapshots kept 14 days, sold logs 35).
* Secrets: `BLIZZARD_CLIENT_ID`, `BLIZZARD_CLIENT_SECRET`, `HOARD_NTFY_TOPIC`, `HOARD_MASTER_KEY`. They are never printed, logged
  or uploaded.

This repo is built from the private hoard-tools repo by `cloud/make_public_repo.py`; change the code there, not here.
