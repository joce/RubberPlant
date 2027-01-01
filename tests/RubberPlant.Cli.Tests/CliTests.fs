module RubberPlant.Cli.Tests.CliTests

open System.IO
open System.Text.Json
open Expecto
open RubberPlant
open RubberPlant.Cli

/// Runs the CLI in a fresh temporary directory containing `koch.rp`.
let private withTempDir (f: string -> unit) =
    let dir = Path.Combine(Path.GetTempPath(), "rubberplant-cli-" + Path.GetRandomFileName())
    Directory.CreateDirectory dir |> ignore
    File.WriteAllText(Path.Combine(dir, "koch.rp"), "settings { derivations = 1; }\naxiom: F-F-F-F;\nF -> F-F+F+F F-F-F+F;\n")

    try
        f dir
    finally
        // Clear the read-only bit set by some tests before deleting.
        for file in Directory.GetFiles dir do
            File.SetAttributes(file, FileAttributes.Normal)

        Directory.Delete(dir, true)

let private run (args: string list) = Program.main (Array.ofList args)

[<Tests>]
let tests =
    testList
        "CLI"
        [ test "render writes an SVG" {
              withTempDir (fun dir ->
                  let out = Path.Combine(dir, "koch.svg")
                  Expect.equal (run [ "render"; Path.Combine(dir, "koch.rp"); "-o"; out ]) 0 "exit code"
                  Expect.stringContains (File.ReadAllText out) "<svg" "")
          }

          test "output to a missing directory is an error, not a crash" {
              withTempDir (fun dir ->
                  let out = Path.Combine(dir, "missing", "koch.svg")
                  Expect.equal (run [ "render"; Path.Combine(dir, "koch.rp"); "-o"; out ]) 1 "exit code")
          }

          test "output to a read-only file is an error, not a crash" {
              withTempDir (fun dir ->
                  let out = Path.Combine(dir, "koch.svg")
                  File.WriteAllText(out, "")
                  File.SetAttributes(out, FileAttributes.ReadOnly)
                  Expect.equal (run [ "render"; Path.Combine(dir, "koch.rp"); "-o"; out ]) 1 "exit code")
          }

          test "missing input file" {
              withTempDir (fun dir -> Expect.equal (run [ "check"; Path.Combine(dir, "nope.rp") ]) 1 "exit code")
          }

          test "--size must exceed twice the margin" {
              withTempDir (fun dir ->
                  let input = Path.Combine(dir, "koch.rp")
                  Expect.equal (run [ "render"; input; "--size"; "1" ]) 2 "size 1"
                  Expect.equal (run [ "render"; input; "--size"; "20" ]) 2 "size 20"
                  // With width-1 lines, 10.5 px is reserved on each side: 21 leaves no room, 22 does.
                  Expect.equal (run [ "render"; input; "--size"; "21"; "-o"; Path.Combine(dir, "x.svg") ]) 1 "size 21"
                  Expect.equal (run [ "render"; input; "--size"; "22"; "-o"; Path.Combine(dir, "x.svg") ]) 0 "size 22")
          }

          test "--seed range: integers a float represents exactly" {
              withTempDir (fun dir ->
                  let input = Path.Combine(dir, "koch.rp")
                  Expect.equal (run [ "check"; input; "--seed"; "9007199254740991" ]) 0 "largest exact integer"
                  Expect.equal (run [ "check"; input; "--seed"; "9007199254740993" ]) 2 "beyond 2^53")
          }

          test "--width must be non-negative" {
              withTempDir (fun dir ->
                  let input = Path.Combine(dir, "koch.rp")
                  Expect.equal (run [ "render"; input; "--width"; "-1" ]) 2 "negative"
                  Expect.equal (run [ "render"; input; "--width"; "0"; "-o"; Path.Combine(dir, "x.svg") ]) 0 "zero is fine")
          }

          test "strokes too wide for the image are an error" {
              withTempDir (fun dir ->
                  let input = Path.Combine(dir, "wide.rp")
                  File.WriteAllText(input, "settings { width = 800; }\naxiom: F;\n")
                  let out = Path.Combine(dir, "wide.svg")
                  Expect.equal (run [ "render"; input; "-o"; out ]) 1 "exit code"
                  Expect.isFalse (File.Exists out) "nothing written")
          }

          test "--tropism and --elasticity override the settings" {
              withTempDir (fun dir ->
                  let input = Path.Combine(dir, "koch.rp")
                  let plain = Path.Combine(dir, "plain.svg")
                  let bent = Path.Combine(dir, "bent.svg")
                  let gravity = Path.Combine(dir, "gravity.svg")
                  Expect.equal (run [ "render"; input; "-o"; plain ]) 0 "plain"

                  Expect.equal
                      (run [ "render"; input; "--tropism"; "1, 0,0"; "--elasticity"; "0.3"; "-o"; bent ])
                      0
                      "bent"

                  Expect.equal (run [ "render"; input; "--tropism"; "-1e-3,0,0"; "-o"; gravity ]) 0 "elasticity stays 0"
                  Expect.notEqual (File.ReadAllText bent) (File.ReadAllText plain) "tropism bends the drawing"
                  Expect.equal (File.ReadAllText gravity) (File.ReadAllText plain) "no bend without elasticity")
          }

          test "--tropism and --elasticity values" {
              withTempDir (fun dir ->
                  let input = Path.Combine(dir, "koch.rp")

                  for bad in [ "1,0"; "1,0,0,0"; "0,0,0"; "a,0,0"; "1,,0"; "1,0,Infinity" ] do
                      Expect.equal (run [ "check"; input; "--tropism"; bad ]) 2 bad

                  for bad in [ "x"; "Infinity"; "NaN" ] do
                      Expect.equal (run [ "check"; input; "--elasticity"; bad ]) 2 bad

                  Expect.equal (run [ "check"; input; "--elasticity"; "-0.5" ]) 0 "negative bends away")
          }

          test "usage errors" {
              Expect.equal (run [ "frobnicate" ]) 2 "unknown command"
              Expect.equal (run [ "render" ]) 2 "missing input"
          }

          test "render writes an OBJ and its MTL" {
              withTempDir (fun dir ->
                  let out = Path.Combine(dir, "tree.obj")
                  Expect.equal (run [ "render"; Path.Combine(dir, "koch.rp"); "-o"; out ]) 0 "exit code"
                  let obj = File.ReadAllText out
                  Expect.stringStarts obj "# RubberPlant\nmtllib tree.mtl\n" "refers to its MTL by file name"
                  Expect.stringContains (File.ReadAllText(Path.Combine(dir, "tree.mtl"))) "newmtl color0" "")
          }

          test "render writes a .gltf and a .glb" {
              withTempDir (fun dir ->
                  let input = Path.Combine(dir, "koch.rp")
                  let gltf, glb = Path.Combine(dir, "tree.gltf"), Path.Combine(dir, "tree.glb")
                  Expect.equal (run [ "render"; input; "-o"; gltf ]) 0 ".gltf"
                  Expect.stringStarts (File.ReadAllText gltf) "{\n  \"asset\"" "JSON"
                  Expect.equal (run [ "render"; input; "-o"; glb; "--sides"; "6"; "--width-scale"; "0.01" ]) 0 ".glb"
                  Expect.equal (File.ReadAllBytes(glb)[0..3]) "glTF"B "binary glTF"
                  Expect.isFalse (File.Exists(Path.Combine(dir, "tree.mtl"))) "no MTL"
                  Expect.equal (run [ "render"; input; "--format"; "glb" ]) 0 "--format glb"
                  Expect.isTrue (File.Exists(Path.Combine(dir, "koch.glb"))) "koch.glb"
                  Expect.equal (run [ "render"; input; "-o"; glb; "--size"; "100" ]) 2 "--size with glTF")
          }

          test "glTF of coordinates beyond float32 is an error, and keeps existing output" {
              withTempDir (fun dir ->
                  let input = Path.Combine(dir, "huge.rp")
                  File.WriteAllText(input, "axiom: F(1e39);")

                  for ext in [ "gltf"; "glb" ] do
                      let out = Path.Combine(dir, "huge." + ext)
                      File.WriteAllText(out, "previous")
                      Expect.equal (run [ "render"; input; "-o"; out ]) 1 ext
                      Expect.equal (File.ReadAllText out) "previous" "existing output kept"

                  Expect.equal (run [ "render"; input; "-o"; Path.Combine(dir, "huge.obj") ]) 0 "OBJ is fine")
          }

          test "the format comes from the extension, case-insensitive" {
              withTempDir (fun dir ->
                  let out = Path.Combine(dir, "TREE.OBJ")
                  Expect.equal (run [ "render"; Path.Combine(dir, "koch.rp"); "-o"; out ]) 0 "exit code"
                  Expect.stringStarts (File.ReadAllText out) "# RubberPlant" "an OBJ"
                  Expect.isTrue (File.Exists(Path.Combine(dir, "TREE.mtl"))) "MTL next to it")
          }

          test "--format without -o names the output after the input" {
              withTempDir (fun dir ->
                  let input = Path.Combine(dir, "koch.rp")
                  Expect.equal (run [ "render"; input; "--format"; "obj" ]) 0 "obj"
                  Expect.isTrue (File.Exists(Path.Combine(dir, "koch.obj"))) "koch.obj"
                  Expect.isTrue (File.Exists(Path.Combine(dir, "koch.mtl"))) "koch.mtl"
                  Expect.equal (run [ "render"; input ]) 0 "svg by default"
                  Expect.isTrue (File.Exists(Path.Combine(dir, "koch.svg"))) "koch.svg")
          }

          test "format errors are usage errors, found before any work" {
              withTempDir (fun dir ->
                  let input = Path.Combine(dir, "koch.rp")
                  let out ext = Path.Combine(dir, "out." + ext)
                  Expect.equal (run [ "render"; input; "-o"; out "png" ]) 2 "unknown extension"
                  Expect.equal (run [ "render"; input; "-o"; Path.Combine(dir, "out") ]) 2 "no extension"
                  Expect.equal (run [ "render"; input; "-o"; out "svg"; "--format"; "obj" ]) 2 "-o and --format disagree"
                  Expect.equal (run [ "render"; input; "-o"; out "obj"; "--format"; "obj" ]) 0 "they agree"
                  Expect.equal (run [ "render"; input; "--format"; "png" ]) 2 "unknown format"
                  Expect.isFalse (File.Exists(out "png")) "nothing written")
          }

          test "options that don't apply to the format are usage errors" {
              withTempDir (fun dir ->
                  let input = Path.Combine(dir, "koch.rp")
                  let out ext = Path.Combine(dir, "out." + ext)
                  Expect.equal (run [ "render"; input; "-o"; out "obj"; "--size"; "100" ]) 2 "--size with OBJ"
                  Expect.equal (run [ "render"; input; "-o"; out "svg"; "--sides"; "6" ]) 2 "--sides with SVG"
                  Expect.equal (run [ "render"; input; "--width-scale"; "auto" ]) 2 "--width-scale with SVG (default)")
          }

          test "options that don't apply to the command are usage errors" {
              withTempDir (fun dir ->
                  let input = Path.Combine(dir, "koch.rp")

                  for opt, value in [ "-o", "x.svg"; "--format", "obj"; "--size", "100"; "--sides", "6"; "--width-scale", "1" ] do
                      Expect.equal (run [ "derive"; input; opt; value ]) 2 $"derive %s{opt}"
                      Expect.equal (run [ "stats"; input; opt; value ]) 2 $"stats %s{opt}"
                      Expect.equal (run [ "check"; input; opt; value ]) 2 $"check %s{opt}"

                  Expect.equal (run [ "render"; input; "--drawing" ]) 2 "render --drawing"
                  Expect.equal (run [ "stats"; input; "--drawing" ]) 2 "stats --drawing"
                  Expect.equal (run [ "check"; input; "--drawing" ]) 2 "check --drawing"
                  Expect.equal (run [ "derive"; input; "--drawing" ]) 0 "derive --drawing"

                  Expect.equal (run [ "render"; input; "--pretty" ]) 2 "render --pretty"
                  Expect.equal (run [ "derive"; input; "--pretty" ]) 2 "derive --pretty"
                  Expect.equal (run [ "check"; input; "--pretty" ]) 2 "check --pretty"
                  Expect.equal (run [ "stats"; input; "--pretty" ]) 0 "stats --pretty"
                  Expect.equal (run [ "fmt"; input; "--pretty" ]) 2 "fmt --pretty"
                  Expect.equal (run [ "fmt"; input; "--drawing" ]) 2 "fmt --drawing"
                  Expect.equal (run [ "render"; input; "--op"; "alpha_rename" ]) 2 "render rejects --op"
                  Expect.equal (run [ "check"; input; "--bounds-json"; "[]" ]) 2 "check rejects --bounds-json"
                  Expect.equal (run [ "fmt"; input; "--bounds-file"; "b.json" ]) 2 "fmt rejects --bounds-file"

                  for opt, value in
                      [ "-o", "x.svg"
                        "--format", "obj"
                        "--size", "100"
                        "--sides", "6"
                        "--surface-div", "3"
                        "--width-scale", "1"
                        "-n", "2"
                        "--derivations", "2"
                        "--time", "1"
                        "--angle", "30"
                        "--step", "2"
                        "--width", "1"
                        "--taper", "10"
                        "--tropism", "0,-1,0"
                        "--elasticity", "0.2"
                        "--seed", "42"
                        "--max-modules", "100"
                        "--max-primitives", "100" ] do
                      Expect.equal (run [ "fmt"; input; opt; value ]) 2 $"fmt rejects %s{opt}"

                  for opt, value in
                      [ "-o", "x.svg"
                        "--format", "obj"
                        "--size", "100"
                        "--sides", "6"
                        "--surface-div", "3"
                        "--width-scale", "1"
                        "-n", "2"
                        "--derivations", "2"
                        "--time", "1"
                        "--angle", "30"
                        "--step", "2"
                        "--width", "1"
                        "--taper", "10"
                        "--tropism", "0,-1,0"
                        "--elasticity", "0.2"
                        "--max-modules", "100"
                        "--max-primitives", "100" ] do
                      Expect.equal (run [ "mutate"; input; "--op"; "alpha_rename"; opt; value ]) 2 $"mutate rejects %s{opt}"

                  Expect.equal (run [ "mutate"; input; "--op"; "alpha_rename"; "--pretty" ]) 2 "mutate rejects --pretty"
                  Expect.equal (run [ "mutate"; input; "--op"; "alpha_rename"; "--drawing" ]) 2 "mutate rejects --drawing"
                  Expect.equal (run [ "mutate"; input ]) 2 "mutate requires --op"
                  Expect.equal (run [ "mutate"; input; "--op"; "not_a_real_op" ]) 2 "mutate rejects unknown --op"
                  Expect.equal (run [ "mutate"; input; "--op"; "param_let_single"; "--bounds-json"; "not-json" ]) 2 "mutate rejects bad --bounds-json"
                  Expect.equal (run [ "mutate"; input; "--op"; "param_let_single"; "--bounds-json"; """[{"name":"a","min":1,"max":2,"default":1.5,"scale":"linear"},{"name":"a","min":3,"max":4,"default":3.5,"scale":"linear"}]""" ]) 2 "mutate rejects duplicate bound names"
                  Expect.equal (run [ "mutate"; input; "--op"; "param_let_single"; "--bounds-json"; "[]"; "--bounds-file"; "b.json" ]) 2 "mutate rejects both --bounds-json and --bounds-file")
          }

          test "--sides and --width-scale values" {
              withTempDir (fun dir ->
                  let input = Path.Combine(dir, "koch.rp")
                  let out = Path.Combine(dir, "out.obj")

                  for bad in [ "2"; "0"; "-3"; "3.5"; "x" ] do
                      Expect.equal (run [ "render"; input; "-o"; out; "--sides"; bad ]) 2 $"--sides %s{bad}"

                  for bad in [ "0"; "-1"; "Infinity"; "NaN"; "x" ] do
                      Expect.equal (run [ "render"; input; "-o"; out; "--width-scale"; bad ]) 2 $"--width-scale %s{bad}"

                  Expect.equal (run [ "render"; input; "-o"; out; "--sides"; "3"; "--width-scale"; "auto" ]) 0 "auto"
                  let triangles = File.ReadAllLines out |> Array.filter (fun l -> l.StartsWith "f ") |> Array.length
                  Expect.equal triangles (32 * 2 * 3) "32 segments, 6 triangles each"
                  Expect.equal (run [ "render"; input; "-o"; out; "--width-scale"; "0.01" ]) 0 "explicit")
          }

          test "--surface-div scoping, validation, and include .s resolution" {
              withTempDir (fun dir ->
                  let surfDir = Directory.CreateDirectory(Path.Combine(dir, "surfaces")).FullName

                  let pts =
                      [ for i in 0..3 do
                            for j in 0..3 -> $"%g{float j / 3.0} %g{float i / 3.0} 0" ]
                      |> String.concat "\n"

                  let surfText =
                      $"""0 1 0 1 0 0
PRECISION S: 2 T: 2
CONTACT POINT: 0 0 0
END POINT: 0 1 0
HEADING: 0 1 0
UP: 0 0 1
SIZE: 1
p0
%s{pts}
"""

                  File.WriteAllText(Path.Combine(surfDir, "leaf.s"), surfText)
                  let input = Path.Combine(dir, "plant.rp")
                  File.WriteAllText(input, "include L = \"surfaces/leaf.s\";\naxiom: F ~L;\n")

                  // --surface-div rejected on derive, stats, check, and svg output (exit 2)
                  Expect.equal (run [ "derive"; input; "--surface-div"; "3" ]) 2 "derive rejects --surface-div"
                  Expect.equal (run [ "stats"; input; "--surface-div"; "3" ]) 2 "stats rejects --surface-div"
                  Expect.equal (run [ "check"; input; "--surface-div"; "3" ]) 2 "check rejects --surface-div"
                  Expect.equal (run [ "render"; input; "-o"; Path.Combine(dir, "out.svg"); "--surface-div"; "3" ]) 2 "svg rejects --surface-div"

                  for bad in [ "0"; "-1"; "1.5"; "x" ] do
                      Expect.equal (run [ "render"; input; "-o"; Path.Combine(dir, "out.obj"); "--surface-div"; bad ]) 2 $"bad --surface-div %s{bad}"

                  Expect.equal (run [ "check"; input ]) 0 "check loads included .s"
                  Expect.equal (run [ "render"; input; "-o"; Path.Combine(dir, "out.svg") ]) 0 "svg renders"
                  Expect.stringContains (File.ReadAllText(Path.Combine(dir, "out.svg"))) "<polygon points=" "svg has surface polygon"

                  let objDefault = Path.Combine(dir, "def.obj")
                  let objDiv4 = Path.Combine(dir, "div4.obj")
                  Expect.equal (run [ "render"; input; "-o"; objDefault ]) 0 "obj default div"
                  Expect.equal (run [ "render"; input; "-o"; objDiv4; "--surface-div"; "4" ]) 0 "obj --surface-div 4"
                  let facesDef = File.ReadAllLines objDefault |> Array.filter (fun l -> l.StartsWith "f ") |> Array.length
                  let facesDiv4 = File.ReadAllLines objDiv4 |> Array.filter (fun l -> l.StartsWith "f ") |> Array.length
                  Expect.equal facesDiv4 (facesDef + 2 * 4 * 4 - 2 * 2 * 2) "surface-div 4 increases surface triangle count"

                  Expect.equal (run [ "render"; input; "-o"; Path.Combine(dir, "out.gltf"); "--surface-div"; "3" ]) 0 "gltf --surface-div"
                  Expect.equal (run [ "render"; input; "-o"; Path.Combine(dir, "out.glb"); "--surface-div"; "3" ]) 0 "glb --surface-div"

                  // Missing .s fails check and render with exit 1
                  let missingRp = Path.Combine(dir, "missing.rp")
                  File.WriteAllText(missingRp, "include L = \"surfaces/nope.s\";\naxiom: ~L;\n")
                  Expect.equal (run [ "check"; missingRp ]) 1 "check fails on missing .s"
                  Expect.equal (run [ "render"; missingRp; "-o"; Path.Combine(dir, "missing.obj") ]) 1 "render fails on missing .s")
          }

          test "an existing OBJ/MTL pair survives a failed render" {
              // Found in review: the OBJ used to be replaced before the MTL failed.
              withTempDir (fun dir ->
                  let input = Path.Combine(dir, "tree.rp")
                  let obj, mtl = Path.Combine(dir, "tree.obj"), Path.Combine(dir, "tree.mtl")
                  File.WriteAllText(input, "axiom: F;")
                  Expect.equal (run [ "render"; input; "-o"; obj ]) 0 "first render"
                  let oldObj, oldMtl = File.ReadAllText obj, File.ReadAllText mtl
                  File.SetAttributes(mtl, FileAttributes.ReadOnly)
                  File.WriteAllText(input, "axiom: '(1) F;")
                  Expect.equal (run [ "render"; input; "-o"; obj ]) 1 "the MTL can't be written"
                  Expect.equal (File.ReadAllText obj) oldObj "OBJ unchanged"
                  Expect.equal (File.ReadAllText mtl) oldMtl "MTL unchanged")
          }

          test "no OBJ is left without its MTL" {
              withTempDir (fun dir ->
                  let obj = Path.Combine(dir, "tree.obj")
                  let mtlDir = Directory.CreateDirectory(Path.Combine(dir, "tree.mtl"))
                  Expect.equal (run [ "render"; Path.Combine(dir, "koch.rp"); "-o"; obj ]) 1 "a directory is in the way"
                  Expect.isFalse (File.Exists obj) "no new OBJ"
                  mtlDir.Delete())
          }

          test "a mesh that can't be built is an error" {
              withTempDir (fun dir ->
                  let input = Path.Combine(dir, "wide.rp")
                  File.WriteAllText(input, "settings { width = 800; }\naxiom: F;\n")
                  let out = Path.Combine(dir, "wide.obj")
                  Expect.equal (run [ "render"; input; "-o"; out ]) 1 "auto width scale impossible"
                  Expect.isFalse (File.Exists out) "nothing written"
                  Expect.equal (run [ "render"; input; "-o"; out; "--width-scale"; "0.001" ]) 0 "explicit is fine")
          }

          test "--max-modules and --max-primitives values and command scoping" {
              withTempDir (fun dir ->
                  let input = Path.Combine(dir, "koch.rp")
                  let out = Path.Combine(dir, "koch.svg")

                  for bad in [ ""; "0"; "-1"; "abc"; "UNLIMITED"; "1.5"; "2147483648" ] do
                      Expect.equal (run [ "derive"; input; "--max-modules"; bad ]) 2 $"derive --max-modules %s{bad}"
                      Expect.equal (run [ "stats"; input; "--max-modules"; bad ]) 2 $"stats --max-modules %s{bad}"
                      Expect.equal (run [ "render"; input; "-o"; out; "--max-primitives"; bad ]) 2 $"render --max-primitives %s{bad}"
                      Expect.equal (run [ "stats"; input; "--max-primitives"; bad ]) 2 $"stats --max-primitives %s{bad}"

                  Expect.equal (run [ "derive"; input; "--max-modules" ]) 2 "missing value for --max-modules"
                  Expect.equal (run [ "stats"; input; "--max-modules" ]) 2 "missing value for stats --max-modules"
                  Expect.equal (run [ "render"; input; "--max-primitives" ]) 2 "missing value for --max-primitives"
                  Expect.equal (run [ "stats"; input; "--max-primitives" ]) 2 "missing value for stats --max-primitives"

                  // Strict command scoping
                  Expect.equal (run [ "check"; input; "--max-modules"; "100" ]) 2 "--max-modules rejected on check"
                  Expect.equal (run [ "check"; input; "--max-primitives"; "100" ]) 2 "--max-primitives rejected on check"
                  Expect.equal (run [ "derive"; input; "--max-primitives"; "100" ]) 2 "--max-primitives rejected on derive"

                  // Unlimited and tight limits
                  Expect.equal (run [ "derive"; input; "--max-modules"; "unlimited" ]) 0 "derive unlimited"
                  Expect.equal (run [ "render"; input; "-o"; out; "--max-modules"; "unlimited"; "--max-primitives"; "unlimited" ]) 0 "render unlimited"
                  Expect.equal (run [ "stats"; input; "--max-modules"; "unlimited"; "--max-primitives"; "unlimited" ]) 0 "stats unlimited")
          }

          test "render, derive, and stats fail cleanly with exit 1 on budget exceeded" {
              withTempDir (fun dir ->
                  let explode = Path.Combine(dir, "explode.rp")
                  File.WriteAllText(explode, "settings { derivations = 40; }\naxiom: F;\nF -> F F;\n")
                  let out = Path.Combine(dir, "explode.svg")

                  Expect.equal (run [ "derive"; explode ]) 1 "default max-modules stops exploding derive"
                  Expect.equal (run [ "render"; explode; "-o"; out ]) 1 "default max-modules stops exploding render"
                  Expect.equal (run [ "stats"; explode ]) 1 "default max-modules stops exploding stats"
                  Expect.isFalse (File.Exists out) "nothing written on module limit error"

                  let prims = Path.Combine(dir, "prims.rp")
                  File.WriteAllText(prims, "axiom: F F F F;\n")
                  Expect.equal (run [ "render"; prims; "-o"; out; "--max-primitives"; "3" ]) 1 "primitive limit hit"
                  Expect.isFalse (File.Exists out) "nothing written on primitive limit error"
                  Expect.equal (run [ "render"; prims; "-o"; out; "--max-primitives"; "4" ]) 0 "exact primitive limit passes"
                  Expect.isTrue (File.Exists out) "written when within budget"

                  Expect.equal (run [ "stats"; prims; "--max-primitives"; "3" ]) 1 "stats primitive limit hit"
                  Expect.equal (run [ "stats"; prims; "--max-primitives"; "4" ]) 0 "stats exact primitive limit passes"

                  let interp = Path.Combine(dir, "interp.rp")
                  File.WriteAllText(interp, "axiom: A;\nA as F F F F;\n")
                  Expect.equal (run [ "derive"; interp; "--max-modules"; "2" ]) 0 "derived string is 1 symbol"
                  Expect.equal (run [ "derive"; interp; "--drawing"; "--max-modules"; "2" ]) 1 "drawing string exceeds limit"
                  Expect.equal (run [ "stats"; interp; "--max-modules"; "2" ]) 1 "stats drawing string exceeds limit")
          }

          test "settings { width_scale = <expr>; } applies to mesh outputs and can be overridden by --width-scale" {
              withTempDir (fun dir ->
                  let input = Path.Combine(dir, "leaf.rp")

                  File.WriteAllText(
                      input,
                      "settings { width_scale = 0.5; }\naxiom: ContourFlat !(2) StartGC F(10) EndGC;\n"
                  )

                  let objSetting = Path.Combine(dir, "setting.obj")
                  let objOverride = Path.Combine(dir, "override.obj")
                  let objAuto = Path.Combine(dir, "auto.obj")

                  Expect.equal (run [ "render"; input; "-o"; objSetting ]) 0 "uses settings width_scale = 0.5"
                  Expect.equal (run [ "render"; input; "-o"; objOverride; "--width-scale"; "2" ]) 0 "CLI --width-scale overrides"
                  Expect.equal (run [ "render"; input; "-o"; objAuto; "--width-scale"; "auto" ]) 0 "CLI --width-scale auto overrides"

                  // Width = 2, k = 0.5 => full width 1.0 => X in [-0.5, 0.5]
                  Expect.stringContains (File.ReadAllText objSetting) "v -0.5 0 0" "width_scale = 0.5 applied"
                  // Width = 2, k = 2.0 => full width 4.0 => X in [-2, 2]
                  Expect.stringContains (File.ReadAllText objOverride) "v -2 0 0" "--width-scale 2 overrides setting"
                  // Width = 2, auto k = 10 / (800 - 22) = 10/778 => X != -0.5
                  Expect.isFalse ((File.ReadAllText objAuto).Contains "v -0.5 0 0") "--width-scale auto overrides setting")
          } ]

/// Runs `f` with stdout and stderr captured; returns its result and raw strings.
let private capturedRaw (f: unit -> 'a) =
    let out, err = new StringWriter(), new StringWriter()
    let oldOut, oldErr = System.Console.Out, System.Console.Error
    System.Console.SetOut out
    System.Console.SetError err

    try
        let r = f ()
        r, out.ToString(), err.ToString()
    finally
        System.Console.SetOut oldOut
        System.Console.SetError oldErr

/// Runs `f` with stdout and stderr captured; returns its result and both outputs' lines.
let private captured (f: unit -> 'a) =
    let r, out, err = capturedRaw f
    let lines (s: string) = s.Split([| "\r\n"; "\n" |], System.StringSplitOptions.RemoveEmptyEntries)
    r, lines out, lines err

let private batch (lines: string list) =
    captured (fun () -> Program.batch (new StringReader(String.concat "\n" lines)))

// Sequenced: these swap the console's writers, which the parallel tests also write to.
[<Tests>]
let batchTests =
    testSequenced
    <| testList
        "CLI batch"
        [ test "runs each line as a command and ends each with its exit code" {
              withTempDir (fun dir ->
                  // A space in the path: quoted.
                  let sub = Directory.CreateDirectory(Path.Combine(dir, "a b")).FullName
                  let input = Path.Combine(sub, "koch.rp")
                  File.Copy(Path.Combine(dir, "koch.rp"), input)
                  let svg = Path.Combine(sub, "koch.svg")
                  let missing = Path.Combine(sub, "missing.rp")

                  let code, out, err =
                      batch
                          [ $"render \"%s{input}\" -o \"%s{svg}\""
                            $"check \"%s{missing}\""
                            $"derive\t\"%s{input}\"  -n 0"
                            "render --bogus"
                            "check \"unclosed.rp" ]

                  Expect.equal code 0 "batch's own exit code"
                  Expect.equal out [| $"wrote %s{svg}"; "exit 0"; "exit 1"; "F-F-F-F"; "exit 0"; "exit 2"; "exit 2" |] "stdout"
                  Expect.isTrue (File.Exists svg) "the SVG is written"
                  Expect.equal err.Length 3 "one error each for the missing file, the bad option and the quote"
                  Expect.equal err[1] "rubberplant: --bogus expects a value" "usage error, without the usage text"
                  Expect.equal err[2] "rubberplant: unclosed double quote" "")
          }

          test "splitting a line into arguments" {
              let split line =
                  match Program.splitLine line with
                  | Ok args -> args
                  | Error msg -> failwith msg

              Expect.equal (split "render  tree.rp\t-o out.svg ") [ "render"; "tree.rp"; "-o"; "out.svg" ] "spaces and tabs"
              Expect.equal (split @"check ""C:\my trees\a.rp""") [ "check"; @"C:\my trees\a.rp" ] "quotes; backslashes as typed"
              Expect.equal (split @"render a.rp -o """"") [ "render"; "a.rp"; "-o"; "" ] "empty argument"
              Expect.equal (split @"render my"" ""tree.rp") [ "render"; "my tree.rp" ] "quotes inside an argument"
              Expect.equal (split "   ") [] "blank line"
              Expect.isError (Program.splitLine @"check ""a.rp") "unclosed quote"
          }

          test "a derived string can start with `exit ` but is never an exit line" {
              withTempDir (fun dir ->
                  let input = Path.Combine(dir, "exit.rp")
                  File.WriteAllText(input, "axiom: exit F;\n")
                  let _, out, _ = batch [ $"derive \"%s{input}\"" ]
                  Expect.equal out [| "exit F"; "exit 0" |] "the client must match the whole `exit <code>` line")
          }

          test "a NUL character is a usage error, and the batch goes on" {
              withTempDir (fun dir ->
                  let input = Path.Combine(dir, "koch.rp")
                  let bad = Path.Combine(dir, "bad\000.svg")
                  let code, out, err = batch [ $"render \"%s{input}\" -o \"%s{bad}\""; $"derive \"%s{input}\" -n 0" ]
                  Expect.equal (code, out) (0, [| "exit 2"; "F-F-F-F"; "exit 0" |]) "stdout"
                  Expect.equal err[0] "rubberplant: a batch line can't contain a NUL character" "")
          }

          test "a blank line is a usage error" {
              let code, out, err = batch [ "   " ]
              Expect.equal (code, out) (0, [| "exit 2" |]) "usage error"
              Expect.equal err[0] "rubberplant: missing command" ""
          }

          test "a batch can't run inside a batch" {
              let code, out, err = batch [ "batch" ]
              Expect.equal (code, out) (0, [| "exit 2" |]) "usage error"
              Expect.stringContains err[0] "can't run inside a batch" ""
          }

          test "batch accepts only optional --json" {
              let code, _, err = captured (fun () -> Program.main [| "batch"; "x" |])
              Expect.equal code 2 "usage error"
              Expect.stringContains err[0] "batch accepts only optional --json" ""

              let code2, _, err2 = captured (fun () -> Program.main [| "batch"; "--json"; "x" |])
              Expect.equal code2 2 "extra arg after --json is usage error"
              Expect.stringContains err2[0] "batch accepts only optional --json" ""
          }

          test "batch stays healthy after module and primitive budget failures" {
              withTempDir (fun dir ->
                  let explode = Path.Combine(dir, "explode.rp")
                  File.WriteAllText(explode, "settings { derivations = 40; }\naxiom: F;\nF -> F F;\n")
                  let koch = Path.Combine(dir, "koch.rp")
                  let svg = Path.Combine(dir, "koch.svg")

                  let code, out, err =
                      batch
                          [ $"derive \"%s{explode}\""
                            $"render \"%s{koch}\" -o \"%s{svg}\" --max-primitives 3"
                            $"derive \"%s{koch}\" -n 0"
                            $"render \"%s{koch}\" -o \"%s{svg}\"" ]

                  Expect.equal code 0 "batch exits cleanly"
                  Expect.equal out [| "exit 1"; "exit 1"; "F-F-F-F"; "exit 0"; $"wrote %s{svg}"; "exit 0" |] "stdout"
                  Expect.equal err.Length 2 "two budget diagnostics"
                  Expect.stringContains err[0] "RP0206" "module limit code"
                  Expect.stringContains err[1] "RP0207" "primitive limit code"
                  Expect.isTrue (File.Exists svg) "subsequent render succeeded")
          }

          test "stats prints compact single-line JSON by default and 2-space LF JSON with --pretty" {
              withTempDir (fun dir ->
                  let input = Path.Combine(dir, "koch.rp")

                  let codeC, rawOutC, rawErrC = capturedRaw (fun () -> run [ "stats"; input; "-n"; "0" ])
                  Expect.equal codeC 0 "compact exit code"
                  Expect.equal rawErrC "" "no stderr"
                  Expect.isTrue (rawOutC.EndsWith "\n") "ends with LF"
                  Expect.isFalse (rawOutC.Contains "\r") "no CR"
                  Expect.isFalse ((rawOutC.TrimEnd '\n').Contains "\n") "single line"

                  use docC = JsonDocument.Parse rawOutC
                  let d = docC.RootElement.GetProperty "derivation"
                  let g = docC.RootElement.GetProperty "geometry"
                  Expect.equal (d.GetProperty("steps").GetInt32()) 0 "steps override applied"
                  Expect.equal (g.GetProperty("segment_count").GetInt32()) 4 "4 segments"

                  let codeP, rawOutP, rawErrP = capturedRaw (fun () -> run [ "stats"; input; "-n"; "0"; "--pretty" ])
                  Expect.equal codeP 0 "pretty exit code"
                  Expect.equal rawErrP "" "no stderr"
                  Expect.isTrue (rawOutP.EndsWith "\n") "pretty ends with LF"
                  Expect.isFalse (rawOutP.Contains "\r") "pretty has no CR"
                  Expect.stringContains rawOutP "\n  \"derivation\": {\n" "2-space indented"
                  use docP = JsonDocument.Parse rawOutP
                  Expect.equal (docP.RootElement.GetProperty("geometry").GetProperty("segment_count").GetInt32()) 4 "parsed pretty")
          }

          test "stats sends warnings to stderr and keeps stdout pure JSON" {
              withTempDir (fun dir ->
                  let input = Path.Combine(dir, "warn.rp")
                  // RP0301 unreachable rule + RP0302 extra turtle parameter + RP0304 vertex outside polygon
                  File.WriteAllText(input, "axiom: F(1,2) .;\nA -> F;\nA -> G;\n")

                  let code, rawOut, rawErr = capturedRaw (fun () -> run [ "stats"; input ])
                  Expect.equal code 0 "exit 0 despite warnings"
                  Expect.stringContains rawErr "RP0301" "checker warning on stderr"
                  Expect.stringContains rawErr "RP0302" "extra param warning on stderr"
                  Expect.stringContains rawErr "RP0304" "vertex warning on stderr"
                  Expect.isFalse ((rawOut.TrimEnd '\n').Contains "\n") "stdout is still single-line JSON"
                  use doc = JsonDocument.Parse rawOut
                  Expect.equal (doc.RootElement.GetProperty("geometry").GetProperty("segment_count").GetInt32()) 1 "valid JSON")
          }

          test "stats emits surface_count, RP0307 warnings on stderr, and fails RP0208 on bad .s" {
              withTempDir (fun dir ->
                  let pts =
                      [ for i in 0..3 do
                            for j in 0..3 -> $"%g{float j / 3.0} %g{float i / 3.0} 0" ]
                      |> String.concat "\n"

                  File.WriteAllText(
                      Path.Combine(dir, "warn.s"),
                      $"0 1 0 1 0 0\nCONTACT POINT: 0 0 0\nEND POINT: 0 1 0\nHEADING: 0 1 0\nUP: 0 0 1\nSIZE: 1\np0\nA: nope\n%s{pts}\n"
                  )

                  let rp = Path.Combine(dir, "surf.rp")
                  File.WriteAllText(rp, "include L = \"warn.s\";\naxiom: ~L;\n")

                  let code, rawOut, rawErr = capturedRaw (fun () -> run [ "stats"; rp ])
                  Expect.equal code 0 "exit 0"
                  Expect.stringContains rawErr "RP0307" "RP0307 on stderr"
                  Expect.isFalse ((rawOut.TrimEnd '\n').Contains "\n") "pure JSON on stdout"
                  use doc = JsonDocument.Parse rawOut
                  Expect.equal (doc.RootElement.GetProperty("geometry").GetProperty("surface_count").GetInt32()) 1 "surface_count"

                  let badRp = Path.Combine(dir, "bad.rp")
                  File.WriteAllText(badRp, "include L = \"missing.s\";\naxiom: ~L;\n")
                  let codeBad, outBad, errBad = capturedRaw (fun () -> run [ "stats"; badRp ])
                  Expect.equal codeBad 1 "exit 1 on RP0208"
                  Expect.equal outBad "" "empty stdout"
                  Expect.stringContains errBad "RP0208" "RP0208 on stderr")
          }

          test "stats reports RP0205 on derived metric overflow with empty stdout" {
              withTempDir (fun dir ->
                  let input = Path.Combine(dir, "overflow.rp")
                  File.WriteAllText(input, "axiom: F(1e308) | F(1e308);\n")

                  let code, rawOut, rawErr = capturedRaw (fun () -> run [ "stats"; input ])
                  Expect.equal code 1 "exit 1"
                  Expect.equal rawOut "" "nothing written to stdout on error"
                  Expect.stringContains rawErr "RP0205" "RP0205 on stderr")
          }

          test "stats works inside batch, including budget failure recovery" {
              withTempDir (fun dir ->
                  let explode = Path.Combine(dir, "explode.rp")
                  File.WriteAllText(explode, "settings { derivations = 40; }\naxiom: F;\nF -> F F;\n")
                  let koch = Path.Combine(dir, "koch.rp")

                  let code, out, err =
                      batch
                          [ $"stats \"%s{koch}\" -n 0"
                            $"stats \"%s{explode}\" --max-modules 1000"
                            $"stats \"%s{koch}\" --max-primitives 3"
                            $"stats \"%s{koch}\" -n 1 --step 2" ]

                  Expect.equal code 0 "batch exits cleanly"
                  Expect.equal out.Length 6 "2 json lines + 4 exit lines"
                  Expect.equal out[1] "exit 0" "first stats ok"
                  Expect.equal out[2] "exit 1" "exploding stats failed"
                  Expect.equal out[3] "exit 1" "primitive limit failed"
                  Expect.equal out[5] "exit 0" "recovery stats ok"

                  use doc1 = JsonDocument.Parse out[0]
                  Expect.equal (doc1.RootElement.GetProperty("geometry").GetProperty("segment_count").GetInt32()) 4 "first stats"
                  use doc2 = JsonDocument.Parse out[4]
                  Expect.equal (doc2.RootElement.GetProperty("geometry").GetProperty("segment_count").GetInt32()) 32 "second stats"
                  Expect.floatClose Accuracy.high (doc2.RootElement.GetProperty("geometry").GetProperty("total_segment_length").GetDouble()) 64.0 "--step override"

                  Expect.equal err.Length 2 "two budget diagnostics"
                  Expect.stringContains err[0] "RP0206" "module limit"
                  Expect.stringContains err[1] "RP0207" "primitive limit")
          }

          test "fmt CLI formats canonical LF source without surface I/O or derivation" {
              withTempDir (fun dir ->
                  // Unresolvable include + comments still format because fmt runs Parser + PrettyPrint only.
                  let rawSrc = "(* comment *)\nsettings{derivations=2;}\ninclude L=\"surfaces/does-not-exist.s\";\naxiom: F-F;\nF->F+F;\n"
                  let fp = Path.Combine(dir, "fmt_test.rp")
                  File.WriteAllText(fp, rawSrc)

                  let code1, out1, err1 = capturedRaw (fun () -> run [ "fmt"; fp ])
                  Expect.equal code1 0 "fmt exit 0"
                  Expect.equal err1 "" "fmt no stderr"
                  Expect.isTrue (out1.EndsWith "\n") "fmt ends with LF"
                  Expect.isFalse (out1.Contains "\r") "fmt has no CR"
                  Expect.stringContains out1 "include L = \"surfaces/does-not-exist.s\";" "include preserved without disk I/O"
                  Expect.stringContains out1 "axiom: F - F;" "spacing normalized"
                  Expect.stringContains out1 "F -> F + F;" "rule formatted"

                  // Idempotence via CLI
                  let fp2 = Path.Combine(dir, "fmt_test2.rp")
                  File.WriteAllText(fp2, out1)
                  let code2, out2, err2 = capturedRaw (fun () -> run [ "fmt"; fp2 ])
                  Expect.equal (code2, err2) (0, "") "second fmt ok"
                  Expect.equal out2 out1 "CLI fmt is idempotent"

                  // Parse error -> exit 1 on stderr, empty stdout
                  let badFp = Path.Combine(dir, "bad.rp")
                  File.WriteAllText(badFp, "axiom: ???;\n")
                  let codeBad, outBad, errBad = capturedRaw (fun () -> run [ "fmt"; badFp ])
                  Expect.equal codeBad 1 "fmt parse error exit 1"
                  Expect.equal outBad "" "fmt parse error empty stdout"
                  Expect.stringContains errBad "RP0025" "parse error diagnostic on stderr")
          }

          test "mutate standalone CLI supports --op, --seed, --bounds-json, --bounds-file, not_applicable, and exit codes" {
              withTempDir (fun dir ->
                  let fp = Path.Combine(dir, "plant.rp")

                  File.WriteAllText(
                      fp,
                      "settings { derivations = 2; angle = 25; }\nlet stem_len = 2.0;\naxiom: Stem(stem_len);\nStem(l) -> F(l) [ +(25) F(l * 0.6) ] Stem(l * 0.8);\n"
                  )

                  let boundsJson = """[{"name":"stem_len","min":1.0,"max":4.0,"default":2.0,"scale":"linear"}]"""
                  let boundsPath = Path.Combine(dir, "bounds.json")
                  File.WriteAllText(boundsPath, boundsJson)

                  // Applied via --bounds-json
                  let c1, o1, e1 = capturedRaw (fun () -> run [ "mutate"; fp; "--op"; "param_let_single"; "--seed"; "3"; "--bounds-json"; boundsJson ])
                  Expect.equal c1 0 "mutate exit 0"
                  Expect.equal e1 "" "no stderr"
                  Expect.isFalse ((o1.TrimEnd '\n').Contains "\n") "single-line JSON"
                  use d1 = JsonDocument.Parse o1
                  Expect.isTrue (d1.RootElement.GetProperty("ok").GetBoolean()) "ok true"
                  Expect.equal (d1.RootElement.GetProperty("op").GetString()) "param_let_single" "op name"
                  Expect.equal (d1.RootElement.GetProperty("direction").GetString()) "forward" "direction"

                  // Exact match via --bounds-file
                  let c2, o2, e2 = capturedRaw (fun () -> run [ "mutate"; fp; "--op"; "param_let_single"; "--seed"; "3"; "--bounds-file"; boundsPath ])
                  Expect.equal c2 0 "bounds-file exit 0"
                  Expect.equal e2 "" "no stderr"
                  Expect.equal o2 o1 "bounds-file matches bounds-json byte-for-byte"

                  // NotApplicable -> exit 0 with ok:false, reason:not_applicable
                  let cNa, oNa, eNa = capturedRaw (fun () -> run [ "mutate"; fp; "--op"; "struct_strip_weight"; "--seed"; "0" ])
                  Expect.equal cNa 0 "not_applicable exits 0"
                  Expect.equal eNa "" "no stderr on not_applicable"
                  use dNa = JsonDocument.Parse oNa
                  Expect.isFalse (dNa.RootElement.GetProperty("ok").GetBoolean()) "ok false"
                  Expect.equal (dNa.RootElement.GetProperty("reason").GetString()) "not_applicable" "reason"

                  // Parse error -> exit 1 with diagnostic on stderr
                  let badFp = Path.Combine(dir, "broken.rp")
                  File.WriteAllText(badFp, "axiom: ???;\n")
                  let cBad, oBad, eBad = capturedRaw (fun () -> run [ "mutate"; badFp; "--op"; "alpha_rename"; "--seed"; "0" ])
                  Expect.equal cBad 1 "parse error exit 1"
                  Expect.equal oBad "" "empty stdout on parse error"
                  Expect.stringContains eBad "RP0025" "parse error diagnostic on stderr"

                  // Bad JSON inside --bounds-file -> exit 2
                  let badBoundsPath = Path.Combine(dir, "bad_bounds.json")
                  File.WriteAllText(badBoundsPath, "{not an array}")
                  Expect.equal (run [ "mutate"; fp; "--op"; "param_let_single"; "--bounds-file"; badBoundsPath ]) 2 "bad bounds-file JSON exit 2"

                  // Missing --bounds-file -> exit 1
                  Expect.equal (run [ "mutate"; fp; "--op"; "param_let_single"; "--bounds-file"; Path.Combine(dir, "missing.json") ]) 1 "missing bounds-file exit 1")
          }

          test "timed DOL-systems: --time, derive, stats, render, check, and conflict errors" {
              withTempDir (fun dir ->
                  let discrete = Path.Combine(dir, "koch.rp")
                  let timed = Path.Combine(dir, "timed.rp")

                  File.WriteAllText(
                      timed,
                      "let k = 2;\naxiom: a(0);\na at 1 -> s(0) a(0);\ns(t) as F(k * t);\n"
                  )

                  // Mutually exclusive flags -> exit 2
                  Expect.equal (run [ "derive"; timed; "-n"; "1"; "--time"; "1" ]) 2 "-n and --time together"
                  Expect.equal (run [ "render"; timed; "-n"; "1"; "--time"; "1" ]) 2 "-n and --time on render"

                  // Invalid --time values -> exit 2
                  for bad in [ "-1"; "-0.001"; "NaN"; "Infinity"; "abc" ] do
                      Expect.equal (run [ "derive"; timed; "--time"; bad ]) 2 $"--time %s{bad}"

                  // Model vs flag mismatch -> exit 1
                  let _, _, errDisc = captured (fun () -> run [ "derive"; discrete; "--time"; "1" ])
                  Expect.equal (run [ "derive"; discrete; "--time"; "1" ]) 1 "--time on discrete model"
                  Expect.stringContains errDisc[0] "--time" "mentions --time"
                  Expect.equal (run [ "check"; discrete; "--time"; "0" ]) 1 "check --time on discrete"

                  let _, _, errTimed = captured (fun () -> run [ "derive"; timed; "-n"; "1" ])
                  Expect.equal (run [ "derive"; timed; "-n"; "1" ]) 1 "-n on timed model"
                  Expect.stringContains errTimed[0] "--derivations" "mentions --derivations"
                  Expect.equal (run [ "check"; timed; "-n"; "0" ]) 1 "check -n on timed"

                  // check with --time on timed model succeeds
                  Expect.equal (run [ "check"; timed; "--time"; "2.5" ]) 0 "check timed with --time"

                  // derive default t = 0 and --time 2.5 (with and without --drawing)
                  let c0, out0, err0 = captured (fun () -> run [ "derive"; timed ])
                  Expect.equal c0 0 "derive default time"
                  Expect.equal err0 [||] "no stderr"
                  Expect.equal out0 [| "a(0)" |] "t = 0"

                  let c1, out1, _ = captured (fun () -> run [ "derive"; timed; "--time"; "2.5" ])
                  Expect.equal c1 0 "derive --time 2.5"
                  Expect.equal out1 [| "s(1.5)s(0.5)a(0.5)" |] "derived at 2.5"

                  let c2, out2, _ = captured (fun () -> run [ "derive"; timed; "--time"; "2.5"; "--drawing" ])
                  Expect.equal c2 0 "derive --time 2.5 --drawing"
                  Expect.equal out2 [| "F(3)F(1)a(0.5)" |] "drawing at 2.5"

                  // stats with --time
                  let cs, rawStats, errStats = capturedRaw (fun () -> run [ "stats"; timed; "--time"; "2.5" ])
                  Expect.equal cs 0 "stats exit 0"
                  Expect.equal errStats "" "stats no stderr"
                  use doc = JsonDocument.Parse rawStats
                  let jd = doc.RootElement.GetProperty "derivation"
                  Expect.equal (jd.GetProperty("steps").GetInt32()) 0 "steps = 0"
                  Expect.floatClose Accuracy.veryHigh (jd.GetProperty("time").GetDouble()) 2.5 "time = 2.5"
                  Expect.equal (jd.GetProperty("total_rule_firings").GetInt32()) 2 "2 divisions"
                  Expect.floatClose Accuracy.high (doc.RootElement.GetProperty("geometry").GetProperty("total_segment_length").GetDouble()) 4.0 "total length 3 + 1 = 4"

                  // render SVG with --time
                  let svg = Path.Combine(dir, "timed.svg")
                  Expect.equal (run [ "render"; timed; "--time"; "2.5"; "-o"; svg ]) 0 "render timed svg"
                  Expect.stringContains (File.ReadAllText svg) "<svg" "wrote svg")
          }

          test "BP.3.5 ?P/?H queries: CLI overrides flow through derive, stats, render, and batch" {
              withTempDir (fun dir ->
                  let qp = Path.Combine(dir, "query.rp")

                  File.WriteAllText(
                      qp,
                      """settings { derivations = 1; angle = 90; step = 1; }
axiom: StartGC + F ?P(0, 0, 0) ?H(0, 0, 0) A EndGC;
?P(x, y, _) ?H(hx, hy, _) < A :
  when y > 2 -> F(y)
  else       -> F(1);
?P(_, _, _) -> empty;
?H(_, _, _) -> empty;
"""
                  )

                  // Default derive: angle=90, step=1 -> P=(-1,0,0), y=0 <= 2 -> A becomes F(1)
                  let cDef, outDef, errDef = captured (fun () -> run [ "derive"; qp ])
                  Expect.equal cDef 0 "default derive exit 0"
                  Expect.equal errDef [||] "no stderr"
                  Expect.equal outDef [| "StartGC+F F(1)EndGC" |] "default derive output"

                  // Overriding --angle 0 --step 3 -> P=(0,3,0), y=3 > 2 -> A becomes F(3)
                  let cOv, outOv, errOv =
                      captured (fun () -> run [ "derive"; qp; "--angle"; "0"; "--step"; "3" ])

                  Expect.equal cOv 0 "override derive exit 0"
                  Expect.equal errOv [||] "no stderr"
                  Expect.equal outOv [| "StartGC+F F(3)EndGC" |] "--angle and --step affect query pass"

                  // Tropism + elasticity override flows into derive, stats, render, and batch
                  let qt = Path.Combine(dir, "qtrop.rp")
                  File.WriteAllText(qt, "settings { derivations = 1; }\naxiom: F(1) F(1) ?P(0, 0, 0) A;\n?P(x, _, _) < A : when x > 0.4 -> F(2) else -> F(1);\n?P(_, _, _) -> empty;\n")

                  let cT0, outT0, _ = captured (fun () -> run [ "derive"; qt ])
                  Expect.equal cT0 0 "no tropism"
                  Expect.equal outT0 [| "F(1)F(1)F(1)" |] "x = 0 -> F(1)"

                  let cT1, outT1, _ =
                      captured (fun () -> run [ "derive"; qt; "--tropism"; "1,0,0"; "--elasticity"; "0.5" ])

                  Expect.equal cT1 0 "with tropism"
                  Expect.equal outT1 [| "F(1)F(1)F(2)" |] "bent x = 0.5 > 0.4 -> F(2)"

                  // stats reflects the overridden query branch (total length 1 + 1 + 2 = 4)
                  let cSt, rawSt, errSt =
                      capturedRaw (fun () -> run [ "stats"; qt; "--tropism"; "1,0,0"; "--elasticity"; "0.5" ])

                  Expect.equal cSt 0 "stats exit 0"
                  Expect.equal errSt "" "stats no stderr"
                  use doc = JsonDocument.Parse rawSt
                  Expect.floatClose Accuracy.high (doc.RootElement.GetProperty("geometry").GetProperty("total_segment_length").GetDouble()) 4.0 "stats sees tropism-driven branch"

                  // render with override succeeds
                  let outSvg = Path.Combine(dir, "qtrop.svg")
                  Expect.equal (run [ "render"; qt; "--tropism"; "1,0,0"; "--elasticity"; "0.5"; "-o"; outSvg ]) 0 "render exit 0"
                  Expect.stringContains (File.ReadAllText outSvg) "<svg" "wrote svg"

                  // batch honors overrides and --max-modules on query pass
                  let qAs = Path.Combine(dir, "qas.rp")
                  File.WriteAllText(qAs, "axiom: A ?P(0, 0, 0);\nA as F F F F;\n")

                  let cb, bout, berr =
                      batch
                          [ $"derive \"%s{qt}\" --tropism 1,0,0 --elasticity 0.5"
                            $"derive \"%s{qAs}\" --max-modules 4"
                            $"derive \"%s{qAs}\" --max-modules 5" ]

                  Expect.equal cb 0 "batch ok"
                  Expect.equal bout[0] "F(1)F(1)F(2)" "batch tropism override"
                  Expect.equal bout[1] "exit 0" "cmd 1 ok"
                  Expect.equal bout[2] "exit 1" "cmd 2 RP0206"
                  Expect.equal bout[3] "A?P(0,4,0)" "cmd 3 succeeds at exact limit 5"
                  Expect.equal bout[4] "exit 0" "cmd 3 ok"
                  Expect.stringContains berr[0] "RP0206" "batch reports RP0206 in query pass")
          }

          test "v1.0-P1 PR 3 derive uses Model.formatLString for lossless typed round-trip" {
              withTempDir (fun dir ->
                  let srcPath = Path.Combine(dir, "typed.rp")
                  let rtPath = Path.Combine(dir, "roundtrip.rp")

                  let prelude =
                      """record Seg { len: float; dir: Vec3; }
module I(Seg);
"""

                  File.WriteAllText(
                      srcPath,
                      prelude
                      + """settings { derivations = 1; }
axiom: I(Seg { len = 1.5; dir = vec3(0, 1, 0); });
I(s) -> do {
  let mut t = s;
  t.len += 0.5;
  produce I(t);
}
"""
                  )

                  let code, outLines, errLines = captured (fun () -> run [ "derive"; srcPath ])
                  Expect.equal code 0 "derive exit 0"
                  Expect.equal errLines [||] "no stderr"
                  Expect.equal outLines [| "I(Seg { len = 2; dir = vec3(0,1,0); })" |] "typed derive formatting"

                  File.WriteAllText(rtPath, prelude + $"axiom: %s{outLines[0]};\n")
                  let codeRt, outRt, errRt = captured (fun () -> run [ "derive"; rtPath ])
                  Expect.equal codeRt 0 "round-trip derive exit 0"
                  Expect.equal errRt [||] "round-trip no stderr"
                  Expect.equal outRt outLines "round-trip output matches byte-for-byte")
          }

          test "v1.0-P1 showcase heroes: 0 warnings, derive->axiom round-trip, mutate not_applicable, and step 0..N parity" {
              let repoRoot = Path.Combine(__SOURCE_DIRECTORY__, "..", "..")

              for heroName in [ "hero_p1_pipe_oak"; "hero_p1_carbon_bough" ] do
                  let heroPath = Path.Combine(repoRoot, "examples", heroName + ".rp")
                  let src = File.ReadAllText heroPath

                  // 1. CLI check: 0 errors, 0 warnings
                  let chkCode, chkOut, chkErr = capturedRaw (fun () -> run [ "check"; heroPath ])
                  Expect.equal chkCode 0 $"%s{heroName}: check exit 0"
                  Expect.equal chkOut "" $"%s{heroName}: check empty stdout"
                  Expect.equal chkErr "" $"%s{heroName}: check 0 warnings"

                  // 2. Pipeline compile + full developmental step 0..N parity: 0 warnings on every step
                  let model, compileWarnings =
                      match Pipeline.compile src with
                      | Ok r -> r
                      | Error ds -> failtestf "%s compile failed: %A" heroName ds

                  Expect.isEmpty compileWarnings $"%s{heroName}: 0 compile warnings"
                  let steps = Expect.wantOk (Derivation.deriveStepsWith Model.Limits.defaults model) $"%s{heroName}: deriveStepsWith ok"
                  Expect.equal steps.Length (model.Settings.Derivations + 1) $"%s{heroName}: steps 0..N"

                  for k = 0 to model.Settings.Derivations do
                      let mk = { model with Settings = { model.Settings with Derivations = k } }
                      let outK = Expect.wantOk (Pipeline.run mk) $"%s{heroName} step %d{k}: Pipeline.run ok"
                      Expect.isEmpty outK.Warnings $"%s{heroName} step %d{k}: 0 turtle/runtime warnings"
                      Expect.equal (Model.formatLString mk outK.Derived) (Model.formatLString mk steps[k]) $"%s{heroName} step %d{k}: deriveStepsWith parity"

                  // 3. CLI derive output re-parses and round-trips losslessly back as `axiom:`
                  let drvCode, drvOut, drvErr = capturedRaw (fun () -> run [ "derive"; heroPath ])
                  Expect.equal drvCode 0 $"%s{heroName}: derive exit 0"
                  Expect.equal drvErr "" $"%s{heroName}: derive no stderr"
                  let derivedStr = drvOut.Trim()
                  let axiomIdx = src.IndexOf "\naxiom:"
                  Expect.isGreaterThanOrEqual axiomIdx 0 $"%s{heroName}: found top-level axiom:"
                  let endMarkerIdx = src.IndexOf("EndGC;", axiomIdx)
                  Expect.isGreaterThanOrEqual endMarkerIdx 0 $"%s{heroName}: found EndGC; terminator"
                  let axiomEnd = endMarkerIdx + "EndGC;".Length
                  let prelude = System.Text.RegularExpressions.Regex.Replace(src.Substring(0, axiomIdx + 1), @"derivations\s*=\s*\d+\s*;", "derivations = 0;")
                  let rtSrc = prelude + "axiom: " + derivedStr + ";" + src.Substring(axiomEnd)

                  match Pipeline.compile rtSrc with
                  | Ok(rtModel, rtWarnings) ->
                      Expect.isEmpty rtWarnings $"%s{heroName}: derive->axiom 0 warnings"
                      Expect.equal (Model.formatLString rtModel rtModel.Axiom) derivedStr $"%s{heroName}: lossless derive->axiom round-trip"
                  | Error ds -> failtestf "%s derive->axiom compile failed: %A" heroName ds

                  // 4. Biological invariants & alternate seeds (0 warnings under randn jitter)
                  for extraSeed in [ 1L; 42L ] do
                      let mSeed = { model with Settings = { model.Settings with Seed = extraSeed } }
                      let outSeed = Expect.wantOk (Pipeline.run mSeed) $"%s{heroName} seed %d{extraSeed}: Pipeline.run ok"
                      Expect.isEmpty outSeed.Warnings $"%s{heroName} seed %d{extraSeed}: 0 warnings"

                  let finalOut = Expect.wantOk (Pipeline.run model) $"%s{heroName}: final Pipeline.run ok"

                  if heroName = "hero_p1_pipe_oak" then
                      // Pipe-Model caliper: trunk Base width > minimum branch I width
                      let baseW =
                          finalOut.Derived
                          |> Array.pick (function
                              | LString.Mod("Base", args) -> Some args[1]
                              | _ -> None)

                      let minBranchW =
                          finalOut.Derived
                          |> Array.choose (function
                              | LString.Mod("I", args) -> Some args[1]
                              | _ -> None)
                          |> Array.min

                      Expect.isGreaterThan baseW (minBranchW * 4.0) "pipe oak trunk caliper significantly exceeds twig caliper"
                  else
                      // Carbon-sink gradient: plump basal fruit mass > crowded distal fruit mass
                      let fruitMasses =
                          finalOut.Derived
                          |> Array.choose (function
                              | LString.Mod("Fr", args) -> Some args[0]
                              | _ -> None)

                      Expect.isGreaterThan fruitMasses.Length 5 "carbon bough bears multiple fruits"
                      Expect.isGreaterThan fruitMasses[0] (fruitMasses[fruitMasses.Length - 1] * 3.0) "basal fruit grows significantly plumper than distal fruit"

                  // 5. CLI mutate returns not_applicable cleanly
                  let mutCode, mutOut, mutErr = capturedRaw (fun () -> run [ "mutate"; heroPath; "--op"; "param_let_single"; "--seed"; "0" ])
                  Expect.equal mutCode 0 $"%s{heroName}: mutate exit 0"
                  Expect.equal mutErr "" $"%s{heroName}: mutate empty stderr"
                  use doc = JsonDocument.Parse mutOut
                  Expect.isFalse (doc.RootElement.GetProperty("ok").GetBoolean()) $"%s{heroName}: mutate ok=false"
                  Expect.equal (doc.RootElement.GetProperty("reason").GetString()) "not_applicable" $"%s{heroName}: mutate reason=not_applicable"
          } ]

[<Tests>]
let batchJsonTests =
    let runBatchJson (lines: string list) =
        let inputText = if List.isEmpty lines then "" else String.concat "\n" lines + "\n"
        use stdin = new StringReader(inputText)
        use stdout = new StringWriter(System.Globalization.CultureInfo.InvariantCulture)
        stdout.NewLine <- "\n"
        let code = Program.batchJsonWith stdin stdout
        let raw = stdout.ToString()
        code, raw

    let parseLines (raw: string) =
        Expect.isFalse (raw.Contains "\r") "NDJSON output uses LF only, never CRLF"

        if raw = "" then
            [||]
        else
            Expect.isTrue (raw.EndsWith "\n") "NDJSON output ends with LF"
            raw.TrimEnd('\n').Split('\n')

    testList
        "CLI batch --json"
        [ test "inline source check, derive, stats, render, and quit return captured LF NDJSON" {
              withTempDir (fun dir ->
                  let kochSrc = "settings { derivations = 1; }\naxiom: F-F-F-F;\nF -> F-F+F+F F-F-F+F;\n"
                  let outSvg = Path.Combine(dir, "inline.svg")
                  let outObj = Path.Combine(dir, "inline.obj")
                  let outGltf = Path.Combine(dir, "inline.gltf")

                  let reqs =
                      [ JsonSerializer.Serialize({| cmd = "check"; source = kochSrc |})
                        JsonSerializer.Serialize({| cmd = "derive"; source = kochSrc; args = [| "-n"; "0" |] |})
                        JsonSerializer.Serialize({| cmd = "derive"; source = "axiom: A;\nA as F;\n"; args = [| "--drawing" |] |})
                        JsonSerializer.Serialize({| cmd = "stats"; source = kochSrc |})
                        JsonSerializer.Serialize({| cmd = "render"; source = kochSrc; args = [| "-o"; outSvg |] |})
                        JsonSerializer.Serialize({| cmd = "render"; source = kochSrc; args = [| "-o"; outObj |] |})
                        JsonSerializer.Serialize({| cmd = "render"; source = kochSrc; args = [| "-o"; outGltf |] |})
                        JsonSerializer.Serialize({| cmd = "quit" |})
                        JsonSerializer.Serialize({| cmd = "check"; source = "should not run" |}) ]

                  let batchCode, raw = runBatchJson reqs
                  Expect.equal batchCode 0 "batch --json exits 0"
                  let lines = parseLines raw
                  Expect.equal lines.Length 8 "quit stops before trailing line"

                  let parseResp (s: string) =
                      let doc = JsonDocument.Parse s
                      let r = doc.RootElement
                      r.GetProperty("exit").GetInt32(), r.GetProperty("stdout").GetString(), r.GetProperty("stderr").GetString()

                  Expect.equal (parseResp lines[0]) (0, "", "") "check ok"
                  Expect.equal (parseResp lines[1]) (0, "F-F-F-F\n", "") "derive -n 0"
                  Expect.equal (parseResp lines[2]) (0, "F\n", "") "derive --drawing"

                  let exit3, out3, err3 = parseResp lines[3]
                  Expect.equal (exit3, err3) (0, "") "stats ok"
                  Expect.isFalse ((out3.TrimEnd '\n').Contains "\n") "compact stats JSON"
                  use statsDoc = JsonDocument.Parse out3
                  Expect.equal (statsDoc.RootElement.GetProperty("geometry").GetProperty("segment_count").GetInt32()) 32 "32 segments"

                  let exit4, out4, _ = parseResp lines[4]
                  Expect.equal exit4 0 "render svg ok"
                  Expect.equal out4 $"wrote %s{outSvg}\n" "render svg stdout"
                  Expect.stringContains (File.ReadAllText outSvg) "<svg" "svg written"

                  let exit5, out5, _ = parseResp lines[5]
                  Expect.equal exit5 0 "render obj ok"
                  Expect.stringContains out5 $"wrote %s{outObj}" "render obj stdout"
                  Expect.isTrue (File.Exists(Path.ChangeExtension(outObj, ".mtl"))) "mtl written"

                  let exit6, _, _ = parseResp lines[6]
                  Expect.equal exit6 0 "render gltf ok"
                  Expect.stringContains (File.ReadAllText outGltf) "\"asset\"" "gltf written"

                  Expect.equal (parseResp lines[7]) (0, "", "") "quit response")
          }

          test "base_dir resolves relative include .s surfaces for inline source and file inputs" {
              withTempDir (fun dir ->
                  let surfDir = Directory.CreateDirectory(Path.Combine(dir, "assets", "surfaces")).FullName

                  let pts =
                      [ for i in 0..3 do
                            for j in 0..3 -> $"%g{float j / 3.0} %g{float i / 3.0} 0" ]
                      |> String.concat "\n"

                  File.WriteAllText(
                      Path.Combine(surfDir, "leaf.s"),
                      $"0 1 0 1 0 0\nCONTACT POINT: 0 0 0\nEND POINT: 0 1 0\nHEADING: 0 1 0\nUP: 0 0 1\nSIZE: 1\np0\n%s{pts}\n"
                  )

                  let inlineSrc = "include L = \"surfaces/leaf.s\";\naxiom: ~L;\n"
                  let baseDir = Path.Combine(dir, "assets")
                  let fileDir = Directory.CreateDirectory(Path.Combine(dir, "other")).FullName
                  let fileRp = Path.Combine(fileDir, "plant.rp")
                  File.WriteAllText(fileRp, inlineSrc)

                  let reqs =
                      [ JsonSerializer.Serialize({| cmd = "stats"; source = inlineSrc; base_dir = baseDir |})
                        JsonSerializer.Serialize({| cmd = "stats"; file = fileRp; base_dir = baseDir |})
                        JsonSerializer.Serialize({| cmd = "check"; source = "include L = \"surfaces/missing.s\";\naxiom: ~L;\n"; base_dir = baseDir |})
                        JsonSerializer.Serialize({| cmd = "quit" |}) ]

                  let code, raw = runBatchJson reqs
                  Expect.equal code 0 "batch exits 0"
                  let lines = parseLines raw
                  Expect.equal lines.Length 4 "4 responses"

                  for i in 0..1 do
                      use doc = JsonDocument.Parse lines[i]
                      Expect.equal (doc.RootElement.GetProperty("exit").GetInt32()) 0 $"idx %d{i} ok"
                      use sdoc = JsonDocument.Parse(doc.RootElement.GetProperty("stdout").GetString())
                      Expect.equal (sdoc.RootElement.GetProperty("geometry").GetProperty("surface_count").GetInt32()) 1 "surface_count=1"

                  use badDoc = JsonDocument.Parse lines[2]
                  Expect.equal (badDoc.RootElement.GetProperty("exit").GetInt32()) 1 "missing .s -> exit 1"
                  let badErr = badDoc.RootElement.GetProperty("stderr").GetString()
                  Expect.stringContains badErr "<inline>" "inline diagnostic label"
                  Expect.stringContains badErr "RP0208" "RP0208 missing surface")
          }

          test "captures large multi-KB warnings cleanly in stderr while keeping stats JSON intact" {
              let manyWarnings =
                  [ for i in 1..150 -> $"A%d{i} -> F; A%d{i} -> G;" ]
                  |> String.concat "\n"
                  |> fun rules -> $"axiom: F;\n%s{rules}\n"

              let reqs =
                  [ JsonSerializer.Serialize({| cmd = "stats"; source = manyWarnings |})
                    JsonSerializer.Serialize({| cmd = "quit" |}) ]

              let code, raw = runBatchJson reqs
              Expect.equal code 0 "batch exits 0"
              let lines = parseLines raw
              use doc = JsonDocument.Parse lines[0]
              let root = doc.RootElement
              Expect.equal (root.GetProperty("exit").GetInt32()) 0 "exit 0 with warnings"
              let stderrText = root.GetProperty("stderr").GetString()
              Expect.isGreaterThan stderrText.Length 8192 "captured >8KB of warnings without deadlock"
              Expect.stringContains stderrText "RP0301" "contains RP0301"
              use statsDoc = JsonDocument.Parse(root.GetProperty("stdout").GetString())
              Expect.equal (statsDoc.RootElement.GetProperty("geometry").GetProperty("segment_count").GetInt32()) 1 "stdout remains pure JSON"
          }

          test "budget recovery, empty inline source, and strict JSON validation errors keep session healthy" {
              withTempDir (fun dir ->
                  let deepJson = String.replicate 20 "[" + "1" + String.replicate 20 "]"

                  let reqs =
                      [ // empty inline source -> RP0110 (exit 1, not exit 2)
                        JsonSerializer.Serialize({| cmd = "check"; source = "" |})
                        // render with inline source without -o -> exit 2
                        JsonSerializer.Serialize({| cmd = "render"; source = "axiom: F;" |})
                        // exploding grammar -> RP0206 (exit 1)
                        JsonSerializer.Serialize({| cmd = "stats"; source = "settings { derivations = 40; }\naxiom: F;\nF -> F F;\n" |})
                        // adversarial JSON & validation errors -> exit 2
                        ""
                        "   "
                        "{not json"
                        "[1,2,3]"
                        deepJson
                        "{\"cmd\":\"check\",\"source\":\"axiom: F;\",\"extra\":1}"
                        "{\"cmd\":\"check\",\"source\":\"axiom: F;\",\"source\":\"axiom: G;\"}"
                        "{\"source\":\"axiom: F;\"}"
                        "{\"cmd\":\"check\",\"file\":\"a.rp\",\"source\":\"axiom: F;\"}"
                        "{\"cmd\":\"check\"}"
                        "{\"cmd\":\"check\",\"file\":\"\"}"
                        "{\"cmd\":\"check\",\"source\":\"axiom: F;\",\"base_dir\":\"\"}"
                        "{\"cmd\":\"check\",\"file\":\"a\\u0000b.rp\"}"
                        "{\"cmd\":\"check\",\"source\":\"axiom: F;\",\"base_dir\":\"dir\\u0000x\"}"
                        "{\"cmd\":\"check\",\"source\":\"axiom: F;\",\"args\":\"--angle\"}"
                        "{\"cmd\":\"check\",\"source\":\"axiom: F;\",\"args\":[123]}"
                        "{\"cmd\":\"check\",\"source\":\"axiom: F;\",\"args\":[\"a\\u0000b\"]}"
                        "{\"cmd\":\"check\",\"source\":\"axiom: F;\",\"args\":[\"extra.rp\"]}"
                        "{\"cmd\":\"batch\",\"source\":\"axiom: F;\"}"
                        "{\"cmd\":\"quit\",\"args\":[\"--bogus\"]}"
                        "{\"cmd\":\"quit\",\"file\":\"a.rp\"}"
                        "{\"cmd\":\"quit\",\"source\":\"axiom: F;\"}"
                        "{\"cmd\":\"quit\",\"base_dir\":\"dir\"}"
                        "{\"cmd\":123,\"source\":\"axiom: F;\"}"
                        "{\"cmd\":\"bogus\",\"source\":\"axiom: F;\"}"
                        "{\"cmd\":\"check\",\"file\":123}"
                        "{\"cmd\":\"check\",\"source\":123}"
                        "{\"cmd\":\"check\",\"source\":\"axiom: F;\",\"base_dir\":123}"
                        "{\"cmd\":\"check\",\"source\":\"\\uD800\"}"
                        "{\"\\uD800\":1}"
                        // null optional fields are accepted; session must still be healthy after all errors
                        "{\"cmd\":\"stats\",\"source\":\"axiom: F;\",\"file\":null,\"base_dir\":null,\"args\":null}"
                        // recovery with file render
                        JsonSerializer.Serialize({| cmd = "render"; file = Path.Combine(dir, "koch.rp"); args = [| "-o"; Path.Combine(dir, "ok.svg") |] |})
                        "{\"cmd\":\"quit\"}" ]

                  File.WriteAllText(Path.Combine(dir, "koch.rp"), "axiom: F;\n")
                  let code, raw = runBatchJson reqs
                  Expect.equal code 0 "batch exits 0"
                  let lines = parseLines raw
                  Expect.equal lines.Length reqs.Length "all requests answered cleanly"

                  let exitOf i =
                      use d = JsonDocument.Parse lines[i]
                      d.RootElement.GetProperty("exit").GetInt32()

                  let errOf i =
                      use d = JsonDocument.Parse lines[i]
                      d.RootElement.GetProperty("stderr").GetString()

                  Expect.equal (exitOf 0) 1 "empty inline source fails compile with exit 1"
                  Expect.stringContains (errOf 0) "RP0110" "empty inline source -> RP0110"
                  Expect.equal (exitOf 1) 2 "inline render without -o -> exit 2"
                  Expect.equal (exitOf 2) 1 "exploding grammar -> exit 1"
                  Expect.stringContains (errOf 2) "RP0206" "exploding -> RP0206"

                  for i in 3 .. 32 do
                      Expect.equal (exitOf i) 2 $"adversarial request %d{i} -> exit 2"

                  Expect.equal (exitOf 33) 0 "null optionals accepted"
                  Expect.equal (exitOf 34) 0 "subsequent file render succeeds"
                  Expect.equal (exitOf 35) 0 "final quit succeeds")
          }

          test "batch --json fmt formats inline and file sources without surface I/O and rejects flags" {
              withTempDir (fun dir ->
                  let rawSrc = "(* comment *)\nsettings{derivations=2;}\ninclude L=\"surfaces/does-not-exist.s\";\naxiom: F-F;\nF->F+F;\n"
                  let fp = Path.Combine(dir, "fmt_test.rp")
                  File.WriteAllText(fp, rawSrc)

                  let reqs =
                      [ JsonSerializer.Serialize({| cmd = "fmt"; source = rawSrc |})
                        JsonSerializer.Serialize({| cmd = "fmt"; file = fp |})
                        JsonSerializer.Serialize({| cmd = "fmt"; source = "axiom: ???;\n" |})
                        JsonSerializer.Serialize({| cmd = "fmt"; source = rawSrc; args = [| "--angle"; "30" |] |})
                        JsonSerializer.Serialize({| cmd = "fmt"; source = rawSrc; args = [| "--max-modules"; "100" |] |})
                        JsonSerializer.Serialize({| cmd = "fmt"; source = rawSrc; base_dir = dir |})
                        "{\"cmd\":\"fmt\",\"source\":\"axiom: F;\",\"base_dir\":null}"
                        JsonSerializer.Serialize({| cmd = "quit" |}) ]

                  let bCode, raw = runBatchJson reqs
                  Expect.equal bCode 0 "batch --json exits 0"
                  let lines = parseLines raw
                  Expect.equal lines.Length 8 "8 responses"

                  let parseResp (s: string) =
                      use d = JsonDocument.Parse s
                      let r = d.RootElement
                      r.GetProperty("exit").GetInt32(), r.GetProperty("stdout").GetString(), r.GetProperty("stderr").GetString()

                  let e0, o0, err0 = parseResp lines[0]
                  Expect.equal (e0, err0) (0, "") "inline fmt ok"
                  Expect.isTrue (o0.EndsWith "\n") "ends with LF"
                  Expect.isFalse (o0.Contains "\r") "no CR"
                  Expect.stringContains o0 "include L = \"surfaces/does-not-exist.s\";" "include preserved without disk I/O"
                  Expect.stringContains o0 "axiom: F - F;" "spacing normalized"
                  Expect.stringContains o0 "F -> F + F;" "rule formatted"

                  let e1, o1, err1' = parseResp lines[1]
                  Expect.equal (e1, err1') (0, "") "file fmt ok"
                  Expect.equal o1 o0 "file fmt matches inline fmt"

                  let e2, o2, err2 = parseResp lines[2]
                  Expect.equal (e2, o2) (1, "") "parse error exit 1"
                  Expect.stringContains err2 "<inline>" "inline label in stderr"

                  let e3, o3, _ = parseResp lines[3]
                  Expect.equal (e3, o3) (2, "") "fmt rejects --angle with exit 2"

                  let e4, o4, _ = parseResp lines[4]
                  Expect.equal (e4, o4) (2, "") "fmt rejects --max-modules with exit 2"

                  let e5, o5, err5 = parseResp lines[5]
                  Expect.equal (e5, o5) (2, "") "fmt rejects non-null base_dir with exit 2"
                  Expect.stringContains err5 "base_dir" "mentions base_dir"

                  let e6, o6, err6 = parseResp lines[6]
                  Expect.equal (e6, o6, err6) (0, "axiom: F;\n", "") "fmt accepts null base_dir"

                  Expect.equal (parseResp lines[7]) (0, "", "") "quit ok")
          }

          test "batch --json mutate supports inline/file sources, bounds-json, not_applicable, and strict flag/base_dir checks" {
              withTempDir (fun dir ->
                  let src = "settings { derivations = 2; }\nlet stem_len = 2.0;\naxiom: Stem(stem_len);\nStem(l) -> F(l) [ +(25) F(l * 0.5) ] Stem(l * 0.8);\n"
                  let fp = Path.Combine(dir, "plant.rp")
                  File.WriteAllText(fp, src)
                  let boundsJson = """[{"name":"stem_len","min":1.0,"max":4.0,"default":2.0,"scale":"linear"}]"""

                  let reqs =
                      [ JsonSerializer.Serialize({| cmd = "mutate"; source = src; args = [| "--op"; "alpha_rename"; "--seed"; "5" |] |})
                        JsonSerializer.Serialize({| cmd = "mutate"; file = fp; args = [| "--op"; "param_let_single"; "--seed"; "2"; "--bounds-json"; boundsJson |] |})
                        JsonSerializer.Serialize({| cmd = "mutate"; source = src; args = [| "--op"; "struct_strip_weight"; "--seed"; "0" |] |})
                        JsonSerializer.Serialize({| cmd = "mutate"; source = "axiom: ???;\n"; args = [| "--op"; "alpha_rename" |] |})
                        JsonSerializer.Serialize({| cmd = "mutate"; source = src; args = [| "--op"; "bogus_op" |] |})
                        JsonSerializer.Serialize({| cmd = "mutate"; source = src; args = [| "--op"; "alpha_rename"; "--angle"; "30" |] |})
                        JsonSerializer.Serialize({| cmd = "mutate"; source = src; base_dir = dir; args = [| "--op"; "alpha_rename" |] |})
                        "{\"cmd\":\"mutate\",\"source\":\"let a = 1;\\naxiom: F(a);\\n\",\"base_dir\":null,\"args\":[\"--op\",\"alpha_rename\",\"--seed\",\"0\"]}"
                        JsonSerializer.Serialize({| cmd = "quit" |}) ]

                  let bCode, raw = runBatchJson reqs
                  Expect.equal bCode 0 "batch --json exits 0"
                  let lines = parseLines raw
                  Expect.equal lines.Length 9 "9 responses"

                  let parseResp (s: string) =
                      use d = JsonDocument.Parse s
                      let r = d.RootElement
                      r.GetProperty("exit").GetInt32(), r.GetProperty("stdout").GetString(), r.GetProperty("stderr").GetString()

                  let e0, o0, err0 = parseResp lines[0]
                  Expect.equal (e0, err0) (0, "") "inline alpha_rename ok"
                  use d0 = JsonDocument.Parse o0
                  Expect.isTrue (d0.RootElement.GetProperty("ok").GetBoolean()) "applied"
                  Expect.equal (d0.RootElement.GetProperty("op").GetString()) "alpha_rename" "op"

                  let e1, o1, err1 = parseResp lines[1]
                  Expect.equal (e1, err1) (0, "") "file param_let_single with bounds-json ok"
                  use d1 = JsonDocument.Parse o1
                  Expect.isTrue (d1.RootElement.GetProperty("ok").GetBoolean()) "applied"

                  let e2, o2, err2 = parseResp lines[2]
                  Expect.equal (e2, err2) (0, "") "not_applicable ok"
                  use d2 = JsonDocument.Parse o2
                  Expect.isFalse (d2.RootElement.GetProperty("ok").GetBoolean()) "ok false"
                  Expect.equal (d2.RootElement.GetProperty("reason").GetString()) "not_applicable" "reason"

                  let e3, o3, err3 = parseResp lines[3]
                  Expect.equal (e3, o3) (1, "") "parse error exit 1"
                  Expect.stringContains err3 "<inline>" "inline label"

                  let e4, o4, _ = parseResp lines[4]
                  Expect.equal (e4, o4) (2, "") "unknown op exit 2"

                  let e5, o5, _ = parseResp lines[5]
                  Expect.equal (e5, o5) (2, "") "forbidden --angle exit 2"

                  let e6, o6, err6 = parseResp lines[6]
                  Expect.equal (e6, o6) (2, "") "non-null base_dir exit 2"
                  Expect.stringContains err6 "base_dir" "mentions base_dir"

                  let e7, o7, err7 = parseResp lines[7]
                  Expect.equal (e7, err7) (0, "") "null base_dir accepted"
                  use d7 = JsonDocument.Parse o7
                  Expect.isTrue (d7.RootElement.GetProperty("ok").GetBoolean()) "ok true"

                  Expect.equal (parseResp lines[8]) (0, "", "") "quit ok")
          }

          test "--max-passes validates values, enforces command scoping, and bounds scheduled derivation across CLI and batch --json" {
              withTempDir (fun dir ->
                  let schedPath = Path.Combine(dir, "sched.rp")

                  let schedSrc =
                      """
settings { derivations = 4; }
schedule {
  init { run g; }
  repeat derivations { run g; }
  finalize { run g; }
}
axiom: F(1);
group g { F(x) -> F(x + 1); }
"""

                  File.WriteAllText(schedPath, schedSrc)
                  let svgOut = Path.Combine(dir, "sched.svg")

                  // Total passes = 1 (init) + 4 (derivations) + 1 (finalize) = 6.
                  Expect.equal (run [ "derive"; schedPath; "--max-passes"; "5" ]) 1 "derive fails at --max-passes 5"
                  Expect.equal (run [ "derive"; schedPath; "--max-passes"; "6" ]) 0 "derive succeeds at --max-passes 6"
                  Expect.equal (run [ "derive"; schedPath; "--max-passes"; "unlimited" ]) 0 "derive succeeds at --max-passes unlimited"
                  Expect.equal (run [ "render"; schedPath; "-o"; svgOut; "--max-passes"; "5" ]) 1 "render fails at --max-passes 5"
                  Expect.equal (run [ "render"; schedPath; "-o"; svgOut; "--max-passes"; "6" ]) 0 "render succeeds at --max-passes 6"
                  Expect.equal (run [ "stats"; schedPath; "--max-passes"; "5" ]) 1 "stats fails at --max-passes 5"
                  Expect.equal (run [ "stats"; schedPath; "--max-passes"; "6" ]) 0 "stats succeeds at --max-passes 6"

                  // Invalid values and command scoping -> usage error (exit 2)
                  Expect.equal (run [ "derive"; schedPath; "--max-passes"; "0" ]) 2 "0 rejected"
                  Expect.equal (run [ "derive"; schedPath; "--max-passes"; "-3" ]) 2 "negative rejected"
                  Expect.equal (run [ "derive"; schedPath; "--max-passes"; "abc" ]) 2 "non-int rejected"
                  Expect.equal (run [ "derive"; schedPath; "--max-passes" ]) 2 "missing value rejected"
                  Expect.equal (run [ "check"; schedPath; "--max-passes"; "10" ]) 2 "check rejects --max-passes"
                  Expect.equal (run [ "fmt"; schedPath; "--max-passes"; "10" ]) 2 "fmt rejects --max-passes"
                  Expect.equal (run [ "mutate"; schedPath; "--op"; "alpha_rename"; "--max-passes"; "10" ]) 2 "mutate rejects --max-passes"

                  // batch --json parity
                  let reqs =
                      [ JsonSerializer.Serialize({| cmd = "derive"; source = schedSrc; args = [| "--max-passes"; "5" |] |})
                        JsonSerializer.Serialize({| cmd = "derive"; source = schedSrc; args = [| "--max-passes"; "6" |] |})
                        JsonSerializer.Serialize({| cmd = "derive"; source = schedSrc; args = [| "--max-passes"; "unlimited" |] |})
                        JsonSerializer.Serialize({| cmd = "check"; source = schedSrc; args = [| "--max-passes"; "6" |] |})
                        JsonSerializer.Serialize({| cmd = "quit" |}) ]

                  let bCode, raw = runBatchJson reqs
                  Expect.equal bCode 0 "batch --json exits 0"
                  let lines = parseLines raw
                  Expect.equal lines.Length 5 "5 responses"

                  let parseResp (s: string) =
                      use d = JsonDocument.Parse s
                      let r = d.RootElement
                      r.GetProperty("exit").GetInt32(), r.GetProperty("stdout").GetString(), r.GetProperty("stderr").GetString()

                  let e0, _, err0 = parseResp lines[0]
                  Expect.equal e0 1 "batch derive fails at max-passes 5"
                  Expect.stringContains err0 "RP0210" "reports RP0210"

                  let e1, o1, err1 = parseResp lines[1]
                  Expect.equal (e1, o1.Trim(), err1) (0, "F(7)", "") "batch derive succeeds at max-passes 6"

                  let e2, o2, err2 = parseResp lines[2]
                  Expect.equal (e2, o2.Trim(), err2) (0, "F(7)", "") "batch derive succeeds at unlimited"

                  let e3, _, _ = parseResp lines[3]
                  Expect.equal e3 2 "batch check rejects --max-passes"

                  Expect.equal (parseResp lines[4]) (0, "", "") "quit ok")
          } ]

// Native AOT: F# printf-style formatting of a value type (`%d`, `%g`, `%c`, `%x`, …) builds its
// formatter by reflection, and the native executable may lack the code for it ("missing native
// code" at run time). In src, only `%s` is allowed; format numbers with `string` first.
[<Tests>]
let aotFormatTests =
    test "src uses printf-style specifiers for strings only" {
        let src = Path.Combine(__SOURCE_DIRECTORY__, "..", "..", "src")
        let specifier = System.Text.RegularExpressions.Regex @"%[-+0#]*[0-9]*(\.[0-9]+)?[a-rt-zA-Z]"

        let files = Directory.GetFiles(src, "*.fs", SearchOption.AllDirectories)

        let offenders =
            [ for file in files do
                  for i, line in Array.indexed (File.ReadAllLines file) do
                      if specifier.IsMatch line && not (line.TrimStart().StartsWith "//") then
                          $"%s{file}(%d{i + 1}): %s{line.Trim()}" ]

        Expect.isNonEmpty files "src found"
        Expect.isEmpty offenders "use %s{string x} instead"
    }
