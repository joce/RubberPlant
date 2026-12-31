module RubberPlant.Backends.Tests.P1ContoursMeshTests

open System
open System.Collections.Generic
open Expecto
open RubberPlant
open RubberPlant.Geometry
open RubberPlant.Backends
open RubberPlant.Backends.Mesh

let private runPipeline (src: string) =
    match Pipeline.compile src |> Result.bind (fun (m, _) -> Pipeline.run m) with
    | Ok out -> out
    | Error ds ->
        let msg = ds |> List.map (Diagnostic.format "<test>") |> String.concat "\n"
        failtestf "pipeline failed:\n%s" msg

let private buildOk (opts: MeshOptions) (geom: Geometry) =
    match Mesh.build opts geom with
    | Ok m -> m
    | Error msg -> failtestf "Mesh.build failed: %s" msg

let private singleGroup (m: Mesh) =
    match m.Groups with
    | [ g ] -> g
    | gs -> failtestf "expected 1 mesh group, got %d" gs.Length

/// Verifies closed oriented 2-manifold invariants and Euler characteristic `V - E + F = 2`.
let private expectClosedManifoldEuler2 (label: string) (g: MeshGroup) =
    let fCount = g.Triangles.Length / 3
    Expect.isGreaterThan fCount 0 $"%s{label}: has triangles"

    // Deduplicate vertices by index (used vertices only)
    let usedVerts = HashSet<int>()
    let directedEdges = Dictionary<struct (int * int), int>()
    let undirectedEdges = HashSet<struct (int * int)>()

    for t = 0 to fCount - 1 do
        let a = g.Triangles[3 * t]
        let b = g.Triangles[3 * t + 1]
        let c = g.Triangles[3 * t + 2]
        Expect.isTrue (a <> b && b <> c && c <> a) $"%s{label}: non-degenerate indices"
        usedVerts.Add a |> ignore
        usedVerts.Add b |> ignore
        usedVerts.Add c |> ignore

        for struct (u, v) in [ struct (a, b); struct (b, c); struct (c, a) ] do
            let prev =
                match directedEdges.TryGetValue(struct (u, v)) with
                | true, n -> n
                | false, _ -> 0

            directedEdges[struct (u, v)] <- prev + 1
            undirectedEdges.Add(struct (min u v, max u v)) |> ignore

    // Every directed edge appears exactly once and has exactly one opposite partner (watertight, oriented)
    for kv in directedEdges do
        let struct (u, v) = kv.Key
        Expect.equal kv.Value 1 $"%s{label}: directed edge (%d{u},%d{v}) appears once"
        let opp =
            match directedEdges.TryGetValue(struct (v, u)) with
            | true, n -> n
            | false, _ -> 0

        Expect.equal opp 1 $"%s{label}: opposite edge (%d{v},%d{u}) appears once (no boundary)"

    let vCount = usedVerts.Count
    let eCount = undirectedEdges.Count
    Expect.equal (vCount - eCount + fCount) 2 $"%s{label}: Euler characteristic V(%d{vCount}) - E(%d{eCount}) + F(%d{fCount}) = 2"

    // All positions and normals finite, all normals unit length
    for i = 0 to g.Positions.Length - 1 do
        Expect.isTrue (Vec3.isFinite g.Positions[i]) $"%s{label}: position[%d{i}] finite"
        Expect.isTrue (Vec3.isFinite g.Normals[i]) $"%s{label}: normal[%d{i}] finite"
        Expect.floatClose Accuracy.high (Vec3.length g.Normals[i]) 1.0 $"%s{label}: normal[%d{i}] unit"

[<Tests>]
let tests =
    testList
        "P1 PR4 Custom Contour Meshes"
        [ test "ContourSides(4) on symmetric square hits all 4 crisp corners cleanly" {
              let src =
                  """
contour sq = closed [(0.5, 0.5), (-0.5, 0.5), (-0.5, -0.5), (0.5, -0.5)];
settings { width = 1; }
axiom: ContourSides(4) Contour(sq) StartGC F(2) EndGC;
"""

              let out = runPipeline src
              let g = buildOk { defaultMeshOptions with WidthScale = Some 1.0 } out.Geometry |> singleGroup
              Expect.equal g.Positions.Length 8 "2 rings * 4 corners"
              Expect.equal (g.Triangles.Length / 3) 8 "4 quads = 8 triangles"

              // Turtle initial frame: H = +Y, L = -X, U = +Z.
              // Square corners in (L, U) = (+-0.5, +-0.5) => X in {+0.5, -0.5}, Z in {+0.5, -0.5}.
              let expectedXZ =
                  [ (-0.5, -0.5)
                    (-0.5, 0.5)
                    (0.5, -0.5)
                    (0.5, 0.5) ]

              let ringAt (yTarget: float) =
                  g.Positions
                  |> Array.filter (fun p -> abs (p.Y - yTarget) < 1e-12)
                  |> Array.sortBy (fun p -> Math.Round(p.X, 6), Math.Round(p.Z, 6))

              for label, yTarget in [ "ring0", 0.0; "ring1", 2.0 ] do
                  let ring = ringAt yTarget
                  Expect.equal ring.Length 4 $"%s{label}: 4 corners"

                  for j = 0 to 3 do
                      let ex, ez = expectedXZ[j]
                      Expect.floatClose Accuracy.veryHigh ring[j].X ex $"%s{label}[%d{j}].X"
                      Expect.floatClose Accuracy.veryHigh ring[j].Y yTarget $"%s{label}[%d{j}].Y"
                      Expect.floatClose Accuracy.veryHigh ring[j].Z ez $"%s{label}[%d{j}].Z"
          }

          test "!(0) collapsed-pole welding on 5-lobed closed custom contour yields watertight V - E + F = 2 manifold" {
              // 5-lobed fluted fruit / root profile with 10 alternating outer/inner points
              let pts =
                  [ for i in 0..9 ->
                        let a = 360.0 * float i / 10.0
                        let r = if i % 2 = 0 then 0.5 else 0.34
                        let struct (s, c) = Builtins.sinCosDeg a
                        $"(%g{r * c}, %g{r * s})" ]
                  |> String.concat ", "

              let pinchedSrc =
                  $"""
curve prof = [(0, 0), (0.25, 0.7), (0.5, 1.0), (0.75, 0.65), (1.0, 0)];
contour flute = closed [%s{pts}];
settings {{ width = 1; }}
axiom: ContourSides(20) Contour(flute) !(prof(0)) StartGC !(prof(0.25)) F(0.4) !(prof(0.5)) F(0.4) !(prof(0.75)) F(0.4) !(prof(1.0)) F(0.4) EndGC;
"""

              let outPinched = runPipeline pinchedSrc
              let gp = buildOk { defaultMeshOptions with WidthScale = Some 1.0 } outPinched.Geometry |> singleGroup
              // 5 sections: pole(y=0), ring1(y=0.4), ring2(y=0.8), ring3(y=1.2), pole(y=1.6) => V = 2 + 3*20 = 62, F = 2*3*20 = 120
              Expect.equal gp.Positions.Length (2 + 3 * 20) "exact welded pole vertex count"
              Expect.equal (gp.Triangles.Length / 3) (2 * 3 * 20) "exact triangle count"
              expectClosedManifoldEuler2 "5-lobed pinched custom contour" gp

              // Verify pole normals point along -Y and +Y
              let botIdx = gp.Positions |> Array.findIndex (fun p -> p.Y = 0.0)
              let topIdx = gp.Positions |> Array.findIndex (fun p -> abs (p.Y - 1.6) < 1e-12)
              Expect.floatClose Accuracy.high gp.Normals[botIdx].Y -1.0 "bottom pole normal -Y"
              Expect.floatClose Accuracy.high gp.Normals[topIdx].Y 1.0 "top pole normal +Y"

              // Also confirm glTF + GLB encode cleanly
              Expect.isOk (Gltf.renderText { defaultMeshOptions with WidthScale = Some 1.0 } outPinched.Geometry) "glTF ok"
              Expect.isOk (Gltf.renderBinary { defaultMeshOptions with WidthScale = Some 1.0 } outPinched.Geometry) "GLB ok"
          }

          test "mid-GC Contour -> ContourBlend -> Contour morph interpolates resampled points via lerp" {
              let src =
                  """
contour c1 = closed [(0.5, 0), (0, 0.5), (-0.5, 0), (0, -0.5)];
contour c2 = closed [(0.25, 0), (0, 0.25), (-0.25, 0), (0, -0.25)];
settings { width = 1; }
axiom: ContourSides(8) Contour(c1) StartGC F(1) ContourBlend(c1, c2, 0.5) F(1) Contour(c2) F(1) EndGC;
"""

              let out = runPipeline src
              let g = buildOk { defaultMeshOptions with WidthScale = Some 1.0 } out.Geometry |> singleGroup
              // 4 sections * 8 vertices = 32 positions
              Expect.equal g.Positions.Length 32 "4 rings * 8 vertices"

              let sortedRing (yTarget: float) =
                  g.Positions
                  |> Array.filter (fun p -> abs (p.Y - yTarget) < 1e-12)
                  |> Array.sortBy (fun p -> Math.Atan2(p.Z, -p.X))

              let r1 = sortedRing 1.0 // c1
              let rMid = sortedRing 2.0 // blend(0.5)
              let r2 = sortedRing 3.0 // c2
              Expect.equal r1.Length 8 "ring 1 has 8 vertices"
              Expect.equal rMid.Length 8 "ring 2 has 8 vertices"
              Expect.equal r2.Length 8 "ring 3 has 8 vertices"

              for j = 0 to 7 do
                  Expect.floatClose Accuracy.veryHigh rMid[j].X (Builtins.lerp r1[j].X r2[j].X 0.5) $"blend X[%d{j}]"
                  Expect.floatClose Accuracy.veryHigh rMid[j].Z (Builtins.lerp r1[j].Z r2[j].Z 0.5) $"blend Z[%d{j}]"
          }

          test "open custom contour follows per-section turtle (L, U) roll and supports mid-GC ContourBlend" {
              let src =
                  """
contour flat_leaf = open [(-0.5, 0), (0, 0), (0.5, 0)];
contour cup_leaf = open [(-0.5, 0.25), (0, 0), (0.5, 0.25)];
settings { width = 1; }
axiom: ContourSides(5) Contour(flat_leaf) StartGC F(1) \(90) ContourBlend(flat_leaf, cup_leaf, 0.5) F(1) Contour(cup_leaf) F(1) EndGC;
"""

              let out = runPipeline src
              let g = buildOk { defaultMeshOptions with WidthScale = Some 1.0 } out.Geometry |> singleGroup
              // 4 sections * 5 vertices = 20 positions; open strip: 3 spans * 4 quads * 2 tris = 24 triangles
              Expect.equal g.Positions.Length 20 "4 sections * 5 vertices"
              Expect.equal (g.Triangles.Length / 3) 24 "open strip triangle count"

              // Ring 0 (y=0) has turtle L = -X, U = +Z (flat along X, Z = 0).
              let ring0 =
                  g.Positions
                  |> Array.filter (fun p -> abs p.Y < 1e-12)
                  |> Array.sortBy _.X

              Expect.equal ring0.Length 5 "ring0 has 5 vertices"
              Expect.floatClose Accuracy.high ring0[0].X -0.5 "ring0 min X = -0.5"
              Expect.floatClose Accuracy.high ring0[4].X 0.5 "ring0 max X = +0.5"

              for p in ring0 do
                  Expect.floatClose Accuracy.high p.Z 0.0 "ring0 flat in Z"

              // Ring 2 (y=2) rolled 90 deg left: L -> +U = +Z, U -> -L = +X.
              // Endpoints of blend(flat, cup, 0.5) are (-0.5, 0.125) and (+0.5, 0.125) in (L, U),
              // which map to (X=+0.125, Z=-0.5) and (X=+0.125, Z=+0.5), with center at (X=0, Z=0).
              let ring2 =
                  g.Positions
                  |> Array.filter (fun p -> abs (p.Y - 2.0) < 1e-12)
                  |> Array.sortBy _.Z

              Expect.equal ring2.Length 5 "ring2 has 5 vertices"
              Expect.floatClose Accuracy.high ring2[0].Z -0.5 "rolled ring2 start along new L (+Z)"
              Expect.floatClose Accuracy.high ring2[0].X 0.125 "rolled ring2 start cup depth along new U (+X)"
              Expect.floatClose Accuracy.high ring2[2].Z 0.0 "rolled ring2 mid Z"
              Expect.floatClose Accuracy.high ring2[2].X 0.0 "rolled ring2 mid X"
              Expect.floatClose Accuracy.high ring2[4].Z 0.5 "rolled ring2 end along new L (+Z)"
              Expect.floatClose Accuracy.high ring2[4].X 0.125 "rolled ring2 end cup depth along new U (+X)"
              Expect.isOk (Gltf.renderText { defaultMeshOptions with WidthScale = Some 1.0 } out.Geometry) "open glTF ok"
          }

          test "Mesh auto width_scale and Svg.render honor Geometry.effectiveWidth for Custom and CustomBlend" {
              // Contour with MaxDiamL = 2.0 (twice nominal Circle width)
              let wideSrc =
                  """
contour wide = closed [(1.0, 0), (0, 0.5), (-1.0, 0), (0, -0.5)];
settings { width = 10; }
axiom: Contour(wide) StartGC F(100) EndGC;
"""

              let outWide = runPipeline wideSrc
              let struct (_, _, hasPts, widest) = Mesh.geometryBoundsAndMaxWidth outWide.Geometry
              Expect.isTrue hasPts "has points"
              Expect.floatClose Accuracy.veryHigh widest 20.0 "effectiveWidth = width(10) * MaxDiamL(2.0) = 20"

              match Svg.render Svg.defaultOptions outWide.Geometry with
              | Error msg -> failtestf "Svg.render failed: %s" msg
              | Ok svg -> Expect.stringContains svg "stroke-width=\"20\"" "SVG stroke width uses effectiveWidth"

              // Contour so wide (effective width = 800) that it cannot fit inside default 800px SVG with 10px margin
              let tooWideSrc =
                  """
contour huge = closed [(2.0, 0), (0, 1.0), (-2.0, 0), (0, -1.0)];
settings { width = 200; }
axiom: Contour(huge) StartGC F(10) EndGC;
"""

              let outTooWide = runPipeline tooWideSrc
              Expect.isError (Mesh.resolveWidthScale defaultMeshOptions outTooWide.Geometry) "auto width_scale rejects oversized custom contour"
              Expect.isError (Svg.render Svg.defaultOptions outTooWide.Geometry) "Svg.render rejects oversized custom contour"

              // Regression: !(0) with ScaleContour(1e308, 1) on a wide custom contour must never leak NaN into SVG or auto width_scale
              let zeroHugeScale =
                  """
contour wide = closed [(5, 0), (0, 1), (-5, 0), (0, -1)];
settings { width = 1; }
axiom: Contour(wide) ScaleContour(1e308, 1) !(0) StartGC F(1) !(1) ScaleContour(1, 1) F(1) EndGC F(1);
"""

              let outZero = runPipeline zeroHugeScale

              match Svg.render Svg.defaultOptions outZero.Geometry with
              | Error msg -> failtestf "Svg.render failed on !(0) ScaleContour(1e308, 1): %s" msg
              | Ok svg -> Expect.isFalse (svg.Contains "NaN") "SVG must never emit stroke-width=\"NaN\""

              Expect.isOk (Mesh.resolveWidthScale defaultMeshOptions outZero.Geometry) "auto width_scale succeeds without NaN"
          }

          test "synthetic SweptMesh edge cases: same-Id distinct CustomContourData cache isolation and overflow rejection" {
              // Two distinct CustomContourData instances both synthesized with Id = 0 must not collide in the cache.
              let cA =
                  match Spline.buildContour 0 "a" true [| struct (0.5, 0.0); struct (0.0, 0.5); struct (-0.5, 0.0); struct (0.0, -0.5) |] with
                  | Ok c -> c
                  | Error msg -> failtest msg

              let cB =
                  match Spline.buildContour 0 "b" true [| struct (0.25, 0.0); struct (0.0, 0.25); struct (-0.25, 0.0); struct (0.0, -0.25) |] with
                  | Ok c -> c
                  | Error msg -> failtest msg

              let h = Vec3.create 0.0 1.0 0.0
              let l = Vec3.create -1.0 0.0 0.0
              let u = Vec3.create 0.0 0.0 1.0

              let mkSec y c =
                  { P = Vec3.create 0.0 y 0.0
                    H = h
                    L = l
                    U = u
                    Width = 1.0
                    ScaleL = 1.0
                    ScaleU = 1.0
                    Color = 0
                    Contour = c }

              let gc =
                  GeneralizedCylinder
                      { Sides = 4
                        Sections = [ mkSec 0.0 (Custom cA); mkSec 1.0 (CustomBlend(cA, cB, 0.5)); mkSec 2.0 (Custom cB) ] }

              let g = buildOk { defaultMeshOptions with WidthScale = Some 1.0 } [ gc ] |> singleGroup
              let maxAbsAt y =
                  g.Positions
                  |> Array.filter (fun p -> abs (p.Y - y) < 1e-12)
                  |> Array.map (fun p -> max (abs p.X) (abs p.Z))
                  |> Array.max

              Expect.floatClose Accuracy.veryHigh (maxAbsAt 0.0) 0.5 "ring 0 uses cA (radius 0.5)"
              Expect.floatClose Accuracy.veryHigh (maxAbsAt 1.0) 0.375 "ring 1 blends cA & cB (radius 0.375, no Id=0 collision)"
              Expect.floatClose Accuracy.veryHigh (maxAbsAt 2.0) 0.25 "ring 2 uses cB (radius 0.25)"

              // Overflowing width * widthScale cleanly returns Error rather than throwing or emitting non-finite mesh
              let hugeGc =
                  GeneralizedCylinder
                      { Sides = 4
                        Sections =
                          [ { mkSec 0.0 (Custom cA) with Width = 10.0 }
                            { mkSec 1.0 (Custom cA) with Width = 10.0 } ] }

              Expect.isError (Mesh.build { defaultMeshOptions with WidthScale = Some 1e308 } [ hugeGc ]) "overflow widthScale rejected"
          } ]
