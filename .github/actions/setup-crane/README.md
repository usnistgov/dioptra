# Set up crane

Build crane with Go and add it to `PATH` for later steps in the job. The caller handles any registry authentication.

## Usage

Run the action after checking out the Dioptra workflow source on a runner with Bash and network access to download Go and its modules.

```yaml
- uses: ./.github/actions/setup-crane
```

## Version selection

The action selects the latest stable release available in the `0.20.x` series through Go's module resolver. The minimum supported patch is 0.20.7. The action logs the installed version, and future runs can pick up new patch releases within the same series.
