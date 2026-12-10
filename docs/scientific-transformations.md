# Record-local scientific transformations

IAS treats each stored native observation as raw. A recipe adds virtual outputs without rewriting acquisitions. Transformations are built-in, versioned functions with explicit input bindings, coefficients, units, and scientific references. Inspect the catalog from Archive Settings or call `icyseas_ias.transformations.catalog()` in Python.

The retrieval order is **raw → transform → filter → smooth → derived calculation → interpolate or aggregate → output quality checks**. Choose **Before filter and smoothing** for instrument conversions and quantities used as filter inputs. Choose **After smoothing** for properties of smoothed observations, such as density. These choices give different products for nonlinear equations.

A transform-stage input bound to a stored channel reads its native value. A derived-stage input bound to a stored channel uses the channel’s filtered and smoothed values under the selected profile. For channels with historical archive calibration, use **Start from stored raw values** to bypass that calibration for the profile channel. Transform outputs can have smoothing and interpolation settings. Derived outputs can have interpolation, aggregation, and output QC settings. Set a transformation's units through its formula or add another explicit conversion step.

Bindings refer to numeric fields or earlier outputs from the same acquisition stream. A typed input checks both its scientific quantity and its units. For an unclassified field, enter its documented quantity and units with a calibration sheet or deployment reference. A declaration cannot override conflicting archive metadata. Review older recipes whose typed bindings lack those declarations. Each acquisition is identified by its segment and record IDs, including when timestamps repeat. Constants such as station latitude and longitude are explicit recipe inputs. A pre-smoothing range filter uses the formula's output units and applies to that transformed output and outputs that depend on it. Missing inputs and invalid formula results remain unavailable and carry row diagnostics.

## Build and compare a recipe

1. Open **Archive settings** and add steps under **Scientific transformations**.
2. Choose a stream, formula and stage. Bind every input to a field, earlier output, or documented constant. Set a unique output key and supply coefficients from the relevant calibration sheet.
3. Set temporal and quality policies on the input and output channels, then use **Preview without saving** or **Save and use in Explorer**.
4. In Explorer, select the recipe inputs and outputs for comparison and run a query. Use the observation view to inspect source values and transformation diagnostics. **Export displayed CSV** uses the last displayed query, including its value display choice, and exports every row and flag. Compare the `display_value`, `stored_raw_value`, `archive_policy_value`, and `processed_value` columns and their units. Keep the processing manifest with the CSV.

For a CTD stream with conductivity documented in S/m, use the S/m-to-mS/cm transform before calculating Practical Salinity. Bind conductivity, ITS-90 in-situ temperature, and sea pressure to the PSS-78 calculation. A downstream TEOS-10 recipe can derive Absolute Salinity with documented coordinates, Conservative Temperature, in-situ density, σ₀, and sound speed. Depth takes sea pressure and latitude and is positive down. Use an explicit station location only when it represents the intended calculation. Configure separate recipe keys when you need both salinity before filtering and salinity recalculated from smoothed fields.

The catalog covers the core CTD products, selected Sea-Bird sensor conversions, static SBE 43 oxygen, oxygen solubility/saturation/utilization, pH, PAR, fluorescence, turbidity, optical scattering and beam attenuation. Instrument-specific recipes require the matching signal type and calibration coefficients. Publisher fields with unspecified units require reviewed metadata before binding to a unit-specific formula. Keep separately sampled ADC and CTD streams separate. Sensor lag, hysteresis, thermal mass, and other history-dependent operations are outside the transformation catalog. Existing temporal smoothing remains a separate retrieval stage.

## Reproduce an export

The manifest pins the full profile, formula implementations, effective parameters and constants, operation order, and manual review revision. Transformation exports also hash the acquisition segments and configuration files used by the query. Copying a byte-identical archive preserves replay. Use a preserved archive snapshot when appending, recompacting, or replacing segments would change those bytes.

```python
import json
from pathlib import Path

from icyseas_ias import Archive
from icyseas_ias.replay import replay_recipe

archive = Archive.open("deployment-archive")
manifest = json.loads(Path("ias-export.analysis.json").read_text())
for row in replay_recipe(archive, manifest):
    print(row["timestamp_ns"], row["channel"], row["value"])
```

Replay checks the recorded formula and recipe identities, the scientific source bytes, and the manual review revision. It reports unavailable inputs or implementations explicitly. Results are scientific values and diagnostics. The export's CSV checksum separately identifies the serialized file.
