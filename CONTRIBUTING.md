# Contributing

Thanks for your interest in AI Visibility Monitor. Issues and pull requests are welcome.

## Before you start

- For anything larger than a small fix, open an issue first, so we can agree on the approach before you write code.
- Read [docs/development.md](docs/development.md) (code layout, conventions) and [docs/testing.md](docs/testing.md).
- Keep the code brand-neutral: no company, brand, prompt or analysis of a particular instance in `src/`, `tests/` or
  the docs. An instance's own settings belong in its configuration folder
  ([docs/configuration.md](docs/configuration.md)). Test fixtures are written by hand, never copied from collected
  data. The maintainer's side runs a check with a private word list; it only warns on a pull request from a fork, so
  you may be asked to change a name it finds.
- Update the docs in `docs/` in the same pull request as the behaviour they describe.

## Pull requests

- One change per pull request, with tests. The suite must pass on SQLite and on Postgres (CI runs both).
- Describe what changes and why. Link the issue.
- By opening a pull request you confirm you have read and agree to the Contributor License Agreement below, and the
  pull request description must say so: "I agree to the Contributor License Agreement in CONTRIBUTING.md." A pull
  request without it can't be merged.

## Contributor License Agreement

This agreement is between you ("You") and the copyright holder of AI Visibility Monitor named in the NOTICE file
(the "Maintainer"). It applies to every contribution You submit to the project, in any form (code, documentation,
tests or other material: a "Contribution").

1. **Copyright licence.** You grant the Maintainer, and recipients of software distributed by the Maintainer, a
   perpetual, worldwide, non-exclusive, no-charge, royalty-free, irrevocable licence to reproduce, prepare derivative
   works of, publicly display, publicly perform, sublicense and distribute Your Contributions and such derivative
   works, under any licence terms, including the GNU Affero General Public License and proprietary or commercial
   licences.
2. **Patent licence.** You grant the Maintainer, and recipients of software distributed by the Maintainer, a
   perpetual, worldwide, non-exclusive, no-charge, royalty-free, irrevocable patent licence to make, have made, use,
   offer to sell, sell, import and otherwise transfer Your Contributions, for patent claims licensable by You that are
   necessarily infringed by Your Contribution alone or by its combination with the project.
3. **Your rights.** You keep the copyright in Your Contributions. Apart from the licences above, You grant no other
   rights.
4. **Your representations.** You represent that each Contribution is Your original work, or that You have the right
   to submit it under this agreement; that if Your employer has rights in what You create, You have permission to make
   the Contribution on its behalf or it has waived those rights; and that You will tell the Maintainer if any of this
   stops being true.
5. **No warranty.** Unless required by law, You provide Your Contributions "as is", without warranties or conditions
   of any kind.
6. **Material that is not Yours.** If You submit work that is not Your original creation, You do so separately from
   any Contribution, saying so, identifying its source and licence, and marking it clearly.

The licences in sections 1 and 2 let the Maintainer distribute the project under the AGPL-3.0 and also under other
licences (dual licensing).
