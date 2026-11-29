module RubberPlant.Tests.TurtleTests

open Expecto
open RubberPlant
open RubberPlant.Geometry
open RubberPlant.Model
open RubberPlant.Tests.TestUtil
open RubberPlant.Tests.CheckerTests

let draw (src: string) : Geometry * Diagnostic list =
    let m, _ = compileOk src

    match Pipeline.run m with
    | Ok o -> o.Geometry, o.Warnings
    | Error ds -> failtestf "failed:\n%s" (formatDiags ds)

let drawError (src: string) : Diagnostic =
    let m, _ = compileOk src

    match Pipeline.run m with
    | Ok o -> failtestf "expected an error, got %A" o.Geometry
    | Error [ d ] -> d
    | Error ds -> failtestf "expected one error, got:\n%s" (formatDiags ds)

let v x y z = Vec3.create x y z

let close (a: Vec3) (b: Vec3) =
    abs (a.X - b.X) < 1e-9 && abs (a.Y - b.Y) < 1e-9 && abs (a.Z - b.Z) < 1e-9

let segments (g: Geometry) =
    g
    |> List.choose (function
        | Segment(p0, p1, _, _) -> Some(p0, p1)
        | _ -> None)

let expectPath (g: Geometry) (points: Vec3 list) =
    let segs = segments g
    let actual = (segs |> List.map fst) @ [ snd (List.last segs) ]

    if List.length actual <> List.length points || not (List.forall2 close actual points) then
        failtestf "expected %A, got %A" points actual

let dot (a: Vec3) (b: Vec3) = a.X * b.X + a.Y * b.Y + a.Z * b.Z

let cross (a: Vec3) (b: Vec3) =
    v (a.Y * b.Z - a.Z * b.Y) (a.Z * b.X - a.X * b.Z) (a.X * b.Y - a.Y * b.X)

type Rotation =
    | Turn of float
    | Pitch of float
    | Roll of float

let frameStaysOrthonormal (rotations: Rotation list) =
    let angle =
        function
        | Turn a
        | Pitch a
        | Roll a -> a

    let finite =
        rotations |> List.forall (fun r -> System.Double.IsFinite(angle r))

    let apply t r =
        match r with
        | Turn a -> Turtle.turn a t
        | Pitch a -> Turtle.pitch a t
        | Roll a -> Turtle.roll a t

    let t = rotations |> List.fold apply (Turtle.initialState defaultSettings)
    let eps = 1e-6
    let unit (a: Vec3) = abs (dot a a - 1.0) < eps
    let hl = cross t.H t.L

    not finite
    || (unit t.H
        && unit t.L
        && unit t.U
        && abs (dot t.H t.L) < eps
        && abs (dot t.H t.U) < eps
        && abs (dot t.L t.U) < eps
        && abs (hl.X - t.U.X) < eps
        && abs (hl.Y - t.U.Y) < eps
        && abs (hl.Z - t.U.Z) < eps)

let private polygonsOf (g: Geometry) =
    g
    |> List.choose (function
        | Polygon(vs, _) -> Some vs
        | _ -> None)

let private expectVertices (expected: Vec3 list) (actual: Vec3 list) =
    if List.length actual <> List.length expected || not (List.forall2 close actual expected) then
        failtestf "expected vertices %A, got %A" expected actual

let private isOrthonormal (t: Turtle.State) =
    let eps = 1e-6
    let unit (a: Vec3) = abs (dot a a - 1.0) < eps
    let hl = cross t.H t.L

    unit t.H
    && unit t.L
    && unit t.U
    && abs (dot t.H t.L) < eps
    && abs (dot t.H t.U) < eps
    && abs (dot t.L t.U) < eps
    && abs (hl.X - t.U.X) < eps
    && abs (hl.Y - t.U.Y) < eps
    && abs (hl.Z - t.U.Z) < eps

let private start = Turtle.initialState defaultSettings
let private s30 = sin (System.Math.PI / 6.0)
let private c30 = cos (System.Math.PI / 6.0)

/// With T = (1, 0, 0) and the turtle facing +Y, |H × T| = 1, so sin α = e.
let private sideways e = $"settings {{ tropism = (1, 0, 0); elasticity = %g{e}; }}\n"

let bendKeepsFrameOrthonormal (rotations: Rotation list) (tx: float, ty: float, tz: float) (e: float) =
    let apply t r =
        match r with
        | Turn a -> Turtle.turn a t
        | Pitch a -> Turtle.pitch a t
        | Roll a -> Turtle.roll a t

    let angle =
        function
        | Turn a
        | Pitch a
        | Roll a -> a

    let finite = List.forall System.Double.IsFinite [ tx; ty; tz; e ]
    let small = List.forall (fun x -> abs x < 1e6) [ tx; ty; tz ]

    if not finite || not small || rotations |> List.exists (angle >> System.Double.IsFinite >> not) then
        true
    else
        let len = sqrt (tx * tx + ty * ty + tz * tz)

        if len < 1e-3 then
            true
        else
            let tHat = (1.0 / len) * v tx ty tz
            let t = rotations |> List.fold apply start
            let bent = List.fold (fun t _ -> Turtle.bend tHat e t) t [ 1..10 ]
            isOrthonormal bent

let v02 =
    testList
        "v0.2"
        [ testList
              "polygons"
              [ test "{ starts an empty polygon" {
                    match draw "axiom: {f+f+f};" |> fst |> polygonsOf with
                    | [ vs ] -> expectVertices [ v 0 1 0; v -1 1 0; v -1 0 0 ] vs
                    | ps -> failtestf "unexpected %A" ps
                }

                test ". records the current position, repeats included" {
                    match draw "axiom: { . f . };" |> fst |> polygonsOf with
                    | [ vs ] -> expectVertices [ v 0 0 0; v 0 1 0; v 0 1 0 ] vs
                    | ps -> failtestf "unexpected %A" ps
                }

                test ". goes to the innermost polygon" {
                    match draw "axiom: { . { f . } f };" |> fst |> polygonsOf with
                    | [ inner; outer ] ->
                        expectVertices [ v 0 1 0; v 0 1 0 ] inner
                        expectVertices [ v 0 0 0; v 0 2 0 ] outer
                    | ps -> failtestf "unexpected %A" ps
                }

                test ". outside a polygon: one warning per drawing" {
                    let g, warnings = draw "axiom: . F . [ . ];"
                    Expect.equal (List.length g) 1 "the segment only"
                    Expect.equal (warnings |> List.map _.Code) [ Codes.VertexOutsidePolygon ] ""
                }

                test ". ignores parameters, with a warning" {
                    let g, warnings = draw "axiom: { .(5) f };"
                    Expect.equal (List.length (polygonsOf g)) 1 ""
                    Expect.equal (warnings |> List.map _.Code) [ Codes.ExtraTurtleParameters ] ""
                }

                test "G draws but records no vertex" {
                    let g, _ = draw "axiom: { . G + G(2) . };"
                    expectPath g [ v 0 0 0; v 0 1 0; v -2 1 0 ]

                    match polygonsOf g with
                    | [ vs ] -> expectVertices [ v 0 0 0; v -2 1 0 ] vs
                    | ps -> failtestf "unexpected %A" ps
                }

                test "G uses the step setting" {
                    let g, _ = draw "settings { step = 3; }\naxiom: G;"
                    expectPath g [ v 0 0 0; v 0 3 0 ]
                }

                test "G is predefined by the turtle" {
                    expectError Codes.NamespaceClash 1 "let G = 1;\naxiom: F;"
                } ]

          testList
              "$ roll to horizontal"
              [ test "levels L and points U up" {
                    let t = start |> Turtle.pitch 90.0 |> Turtle.roll 30.0 |> Turtle.rollToHorizontal
                    Expect.isTrue (close t.H (v 0 0 -1)) $"H unchanged: %A{t.H}"
                    Expect.isTrue (close t.L (v -1 0 0)) $"L = V x H / |V x H|: %A{t.L}"
                    Expect.isTrue (close t.U (v 0 1 0)) $"U = H x L: %A{t.U}"
                }

                test "oblique heading" {
                    let before = start |> Turtle.pitch 45.0 |> Turtle.roll 77.0 |> Turtle.turn 10.0
                    let t = Turtle.rollToHorizontal before
                    Expect.isTrue (close t.H before.H) "H unchanged"
                    Expect.floatClose Accuracy.veryHigh t.L.Y 0.0 "L is horizontal"
                    Expect.isGreaterThan t.U.Y 0.0 "U points up"
                    Expect.isTrue (isOrthonormal t) "orthonormal, right-handed"
                }

                test "a turn after $ stays in the horizontal plane" {
                    let g, _ = draw "axiom: &(90) /(30) $ + F;"
                    expectPath g [ v 0 0 0; v -1 0 0 ]
                }

                test "does nothing when H is vertical (cpfg)" {
                    let rolled = start |> Turtle.roll 30.0
                    Expect.equal (Turtle.rollToHorizontal rolled) rolled "the roll is kept"
                    let down = start |> Turtle.turn 180.0 |> Turtle.roll 30.0
                    Expect.equal (Turtle.rollToHorizontal down) down "heading down"
                    let withDollar, _ = draw "axiom: /(30) $ & F;"
                    let without, _ = draw "axiom: /(30) & F;"
                    Expect.equal withDollar without ""
                } ]

          testList
              "tropism"
              [ test "the bend: sin \u03b1 = e |H x T|, toward T" {
                    let g, _ = draw (sideways 0.5 + "axiom: F F;")
                    expectPath g [ v 0 0 0; v 0 1 0; v s30 (1.0 + c30) 0 ]
                }

                test "T along L: H and L turn, U stays" {
                    let t = Turtle.bend (v 1 0 0) 0.5 start
                    Expect.isTrue (close t.H (v s30 c30 0)) $"H: %A{t.H}"
                    Expect.isTrue (close t.L (v -c30 s30 0)) $"L: %A{t.L}"
                    Expect.isTrue (close t.U (v 0 0 1)) $"U is along the axis and doesn't move: %A{t.U}"
                }

                test "the bend is cpfg's, step for step" {
                    // cpfg's bend() transcribed from interpret.c, in cpfg's own frame (its U is our -U).
                    let changeDir (a: Vec3) (b: Vec3) s c = c * a + s * b, c * b - s * a

                    let cpfgBend (tHat: Vec3) (e: float) (h: Vec3, l: Vec3, uc: Vec3) =
                        let s1 = e * dot tHat uc
                        let h1, uc1 = changeDir h uc s1 (sqrt (1.0 - s1 * s1))
                        let s2 = e * dot tHat l
                        let h2, l1 = changeDir h1 l s2 (sqrt (1.0 - s2 * s2))
                        h2, l1, uc1

                    // Fig 2.8d's tropism, from a frame that has turned, pitched and rolled.
                    let t = v -0.61 0.77 -0.19
                    let tHat = (1.0 / sqrt (dot t t)) * t
                    let mutable ours = start |> Turtle.pitch 36.0 |> Turtle.roll 50.0 |> Turtle.turn 20.0
                    let mutable theirs = ours.H, ours.L, -1.0 * ours.U

                    for _ in 1..20 do
                        ours <- Turtle.bend tHat 0.4 ours
                        theirs <- cpfgBend tHat 0.4 theirs

                    let h, l, uc = theirs
                    Expect.isTrue (close ours.H h) $"H: %A{ours.H} vs %A{h}"
                    Expect.isTrue (close ours.L l) $"L: %A{ours.L} vs %A{l}"
                    Expect.isTrue (close ours.U (-1.0 * uc)) $"U: %A{ours.U} vs %A{-1.0 * uc}"
                }

                test "two steps: toward U first, then toward L" {
                    // T = (0, 0, 1) = U: one rotation toward U, sin = e.
                    let up = Turtle.bend (v 0 0 1) 0.5 start
                    Expect.isTrue (close up.H (v 0 c30 s30)) $"H: %A{up.H}"
                    Expect.isTrue (close up.L start.L) "L unchanged"
                    // T halfway between U and -L: two rotations, not one around H x T.
                    let k = 1.0 / sqrt 2.0
                    let both = Turtle.bend (v k 0 k) 0.5 start
                    let s1 = 0.5 * k
                    let c1 = sqrt (1.0 - s1 * s1)
                    let s2 = 0.5 * -k
                    let c2 = sqrt (1.0 - s2 * s2)
                    let h1 = c1 * start.H + s1 * start.U
                    Expect.isTrue (close both.H (c2 * h1 + s2 * start.L)) $"H: %A{both.H}"
                }

                test "negative elasticity bends away from T" {
                    let g, _ = draw (sideways -0.5 + "axiom: F F;")
                    expectPath g [ v 0 0 0; v 0 1 0; v -s30 (1.0 + c30) 0 ]
                }

                test "the sine is clamped" {
                    let g, _ = draw (sideways 5.0 + "axiom: F F;")
                    expectPath g [ v 0 0 0; v 0 1 0; v 1 1 0 ]
                }

                test "T is normalized: only its direction matters" {
                    let unitT, _ = draw (sideways 0.3 + "axiom: F F F;")
                    let longT, _ = draw "settings { tropism = (7, 0, 0); elasticity = 0.3; }\naxiom: F F F;"
                    let hugeT, _ = draw "settings { tropism = (1e300, 0, 0); elasticity = 0.3; }\naxiom: F F F;"
                    let tinyT, _ = draw "settings { tropism = (1e-310, 0, 0); elasticity = 0.3; }\naxiom: F F F;"
                    let smallestT, _ = draw "settings { tropism = (5e-324, 0, 0); elasticity = 0.3; }\naxiom: F F F;"
                    let path g = (segments g |> List.map fst) @ [ snd (List.last (segments g)) ]
                    expectPath longT (path unitT)
                    expectPath hugeT (path unitT)
                    expectPath tinyT (path unitT) // subnormal: 1/m would overflow
                    expectPath smallestT (path unitT)
                }

                test "elasticity 0 disables it" {
                    let g, _ = draw "settings { tropism = (1, 0, 0); }\naxiom: F F;"
                    expectPath g [ v 0 0 0; v 0 1 0; v 0 2 0 ]
                }

                test "no bend when H is parallel to T" {
                    let g, _ = draw "settings { elasticity = 0.5; }\naxiom: F F;"
                    expectPath g [ v 0 0 0; v 0 1 0; v 0 2 0 ] // a vertical stem, against gravity
                    let along, _ = draw "settings { tropism = (0, 1, 0); elasticity = 0.5; }\naxiom: F F;"
                    expectPath along [ v 0 0 0; v 0 1 0; v 0 2 0 ]
                }

                test "f and G bend too" {
                    let g, _ = draw (sideways 0.5 + "axiom: f F;")
                    expectPath g [ v 0 1 0; v s30 (1.0 + c30) 0 ]
                    let g2, _ = draw (sideways 0.5 + "axiom: G F;")
                    expectPath g2 [ v 0 0 0; v 0 1 0; v s30 (1.0 + c30) 0 ]
                }

                test "turns don't bend" {
                    let g, _ = draw (sideways 0.5 + "axiom: + - & ^ / \\ | | $ F;")
                    expectPath g [ v 0 0 0; v 0 1 0 ]
                }

                test "the segment and the vertex come before the bend" {
                    let g, _ = draw (sideways 0.5 + "axiom: { . F F };")
                    expectPath g [ v 0 0 0; v 0 1 0; v s30 (1.0 + c30) 0 ]

                    match polygonsOf g with
                    | [ vs ] -> expectVertices [ v 0 0 0; v 0 1 0; v s30 (1.0 + c30) 0 ] vs
                    | ps -> failtestf "unexpected %A" ps
                }

                test "gravity bends a horizontal branch down" {
                    let g, _ = draw "settings { elasticity = 0.2; }\naxiom: + F F;"

                    match segments g with
                    | [ (_, a); (_, b) ] ->
                        Expect.isTrue (close a (v -1 0 0)) ""
                        Expect.isLessThan b.Y 0.0 "the second segment goes down"
                        Expect.floatClose Accuracy.veryHigh b.Y -0.2 "sin \u03b1 = 0.2"
                    | s -> failtestf "unexpected %A" s
                }

                test "invalid overrides are runtime errors" {
                    let m, _ = compileOk "axiom: F;"

                    for s in
                        [ { m.Settings with Tropism = Vec3.zero }
                          { m.Settings with Tropism = v nan 0 0 }
                          { m.Settings with Elasticity = infinity } ] do
                        match Pipeline.run { m with Settings = s } with
                        | Error [ d ] -> Expect.equal d.Code Codes.InvalidGeometry ""
                        | r -> failtestf "expected an error, got %A" r
                }

                testProperty "bending keeps the frame orthonormal and right-handed" bendKeepsFrameOrthonormal ] ]

let private v03GC =
    let drawWithTrace (src: string) =
        let m, _ = compileOk src

        match Pipeline.run m with
        | Ok o -> o.Geometry, o.TurtleTrace, o.Warnings
        | Error ds -> failtestf "failed:\n%s" (formatDiags ds)

    let gcsOf (g: Geometry) =
        g
        |> List.choose (function
            | GeneralizedCylinder gc -> Some gc
            | _ -> None)

    testList
        "v0.3 generalized cylinders"
        [ test "all 8 GC modules are predefined by the turtle" {
              for name in
                  [ "StartGC"
                    "EndGC"
                    "ContourCircle"
                    "ContourFlat"
                    "ContourCup"
                    "ContourV"
                    "ScaleContour"
                    "ContourSides" ] do
                  expectError Codes.NamespaceClash 1 $"let %s{name} = 1;\naxiom: F;"
          }

          test "StartGC/EndGC lifecycle: 0-1 sections emit nothing, 2+ sections emit GeneralizedCylinder" {
              let g0, ws0 = draw "axiom: StartGC EndGC;"
              Expect.isEmpty g0 "1 section emits nothing"
              Expect.isEmpty ws0 "no warning on 1-section StartGC EndGC"

              let g1, ws1 = draw "axiom: StartGC f EndGC;"
              Expect.isEmpty g1 "f moves without adding GC section"
              Expect.isEmpty ws1 "no warning"

              let g2, ws2 = draw "axiom: StartGC F G(2) EndGC;"
              Expect.isEmpty ws2 "no warning"

              match gcsOf g2 with
              | [ gc ] ->
                  Expect.equal gc.Sides 0 "default Sides = 0 (use MeshOptions.Sides)"
                  Expect.equal gc.Sections.Length 3 "3 cross-sections"
                  Expect.isTrue (close gc.Sections[0].P (v 0 0 0)) "sec 0"
                  Expect.isTrue (close gc.Sections[1].P (v 0 1 0)) "sec 1"
                  Expect.isTrue (close gc.Sections[2].P (v 0 3 0)) "sec 2"
                  Expect.equal gc.Sections[0].Contour Circle "default contour is Circle"
              | other -> failtestf "expected 1 GC, got %A" other
          }

          test "ScaleContour arities 0, 1, 2 and persistence across ! and !(w)" {
              let g, ws =
                  draw
                      "settings { width = 4; taper = 50; }\n\
                       axiom: ScaleContour(2, 0.25) StartGC F ! F !(10) F ScaleContour(3) F ScaleContour F EndGC;"

              Expect.isEmpty ws "no warnings"
              let gc = gcsOf g |> List.exactlyOne
              Expect.equal gc.Sections.Length 6 "6 sections"
              Expect.equal (gc.Sections[0].Width, gc.Sections[0].ScaleL, gc.Sections[0].ScaleU) (4.0, 2.0, 0.25) "sec 0"
              Expect.equal (gc.Sections[1].Width, gc.Sections[1].ScaleL, gc.Sections[1].ScaleU) (4.0, 2.0, 0.25) "sec 1"
              Expect.equal (gc.Sections[2].Width, gc.Sections[2].ScaleL, gc.Sections[2].ScaleU) (2.0, 2.0, 0.25) "bare ! preserves ScaleContour"
              Expect.equal (gc.Sections[3].Width, gc.Sections[3].ScaleL, gc.Sections[3].ScaleU) (10.0, 2.0, 0.25) "!(w) preserves ScaleContour"
              Expect.equal (gc.Sections[4].Width, gc.Sections[4].ScaleL, gc.Sections[4].ScaleU) (10.0, 3.0, 1.0) "1-arg ScaleContour -> (sL, 1)"
              Expect.equal (gc.Sections[5].Width, gc.Sections[5].ScaleL, gc.Sections[5].ScaleU) (10.0, 1.0, 1.0) "0-arg ScaleContour -> (1, 1)"

              Expect.equal (drawError "axiom: ScaleContour(-1, 1) F;").Code Codes.InvalidGeometry "negative sL"
              Expect.equal (drawError "axiom: ScaleContour(1, -0.1) F;").Code Codes.InvalidGeometry "negative sU"
              Expect.equal (drawError "axiom: ScaleContour(log(0), 1) F;").Code Codes.InvalidGeometry "non-finite sL"
          }

          test "ContourSides truncation, default reset, and RP0205 validation" {
              let g, ws =
                  draw
                      "axiom: ContourSides(6.9) StartGC F EndGC \
                       ContourSides(3) StartGC F EndGC \
                       ContourSides StartGC F EndGC;"

              Expect.isEmpty ws "no warnings"
              Expect.equal (gcsOf g |> List.map _.Sides) [ 6; 3; 0 ] "sides truncated / reset"

              for bad in [ "ContourSides(2.9)"; "ContourSides(0)"; "ContourSides(-4)"; "ContourSides(log(0))" ] do
                  Expect.equal (drawError $"axiom: %s{bad} F;").Code Codes.InvalidGeometry bad
          }

          test "ContourCircle, ContourFlat, ContourCup, ContourV defaults and depth morphing" {
              let g, ws =
                  draw
                      "axiom: ContourCup StartGC F ContourCup(0.9) F EndGC \
                       ContourV StartGC F ContourV(-0.2) F EndGC \
                       ContourFlat StartGC F EndGC \
                       ContourCircle StartGC F EndGC;"

              Expect.isEmpty ws "no warnings"
              let gcs = gcsOf g
              Expect.equal gcs.Length 4 "4 GCs"
              Expect.equal (gcs[0].Sections |> List.map _.Contour) [ UCup 0.5; UCup 0.5; UCup 0.9 ] "UCup morph"
              Expect.equal (gcs[1].Sections |> List.map _.Contour) [ VFold 0.5; VFold 0.5; VFold -0.2 ] "VFold morph"
              Expect.equal (gcs[2].Sections |> List.map _.Contour) [ Flat; Flat ] "Flat"
              Expect.equal (gcs[3].Sections |> List.map _.Contour) [ Circle; Circle ] "Circle"

              Expect.equal (drawError "axiom: ContourCup(exp(1000)) F;").Code Codes.InvalidGeometry "non-finite cup depth"
              Expect.equal (drawError "axiom: ContourV(log(0)) F;").Code Codes.InvalidGeometry "non-finite v depth"
          }

          test "mid-GC contour variant or ContourSides switch warns RP0305 once and is ignored" {
              let g1, ws1 = draw "axiom: ContourFlat StartGC F ContourCircle F ContourSides(5) F EndGC;"
              Expect.equal (ws1 |> List.map _.Code) [ Codes.UnbalancedGC ] "one RP0305 warning"
              let gc1 = gcsOf g1 |> List.exactlyOne
              Expect.equal gc1.Sides 0 "ContourSides(5) ignored"
              Expect.isTrue (gc1.Sections |> List.forall (fun s -> s.Contour = Flat)) "contour stayed Flat"

              // Calling the same variant mid-GC (Circle -> Circle, Flat -> Flat) is not a switch
              let _, ws2 = draw "axiom: ContourCircle StartGC F ContourCircle F EndGC ContourFlat StartGC F ContourFlat F EndGC;"
              Expect.isEmpty ws2 "same variant mid-GC does not warn"
          }

          test "pre-tropism ring capture snapshots H before bend" {
              let g, ws = draw (sideways 0.5 + "axiom: StartGC F F EndGC;")
              Expect.isEmpty ws ""
              let gc = gcsOf g |> List.exactlyOne
              Expect.isTrue (close gc.Sections[0].H (v 0 1 0)) "sec 0 H"
              Expect.isTrue (close gc.Sections[1].H (v 0 1 0)) "sec 1 H captured before bend"
              Expect.isTrue (close gc.Sections[2].H (v s30 c30 0)) "sec 2 H from bent heading before second bend"
          }

          test "polygons suspend active GC without losing sections" {
              let g, ws = draw "axiom: StartGC F { . F G . } F EndGC;"
              Expect.isEmpty ws ""
              let segs = segments g
              Expect.equal segs.Length 2 "F and G inside {...} emitted segments"
              Expect.equal (polygonsOf g).Length 1 "polygon emitted"
              let gc = gcsOf g |> List.exactlyOne
              Expect.equal gc.Sections.Length 3 "only F before and F after {...} added sections"
          }

          test "branching [/] forks GC cleanly, auto-emits on ], and allows StartGC replacement at 1 section" {
              let g, trace, ws = drawWithTrace "axiom: StartGC F [ + F ] [ + ] [ EndGC ContourFlat StartGC F EndGC ] [ + StartGC F F EndGC ] F EndGC;"
              Expect.isEmpty ws "no warnings on valid forks and replacements"
              let gcs = gcsOf g
              Expect.equal gcs.Length 4 "3 branch GCs + 1 trunk GC"
              // Branch 0: forked Circle at depth 1
              Expect.equal gcs[0].Sections.Length 2 "forked branch"
              Expect.equal gcs[0].Sections[0].Contour Circle "forked contour"
              // Branch 1: replaced via EndGC + ContourFlat + StartGC at depth 1
              Expect.equal gcs[1].Sections[0].Contour Flat "replaced with Flat"
              // Branch 2: replaced 1-section fork directly with StartGC at depth 1
              Expect.equal gcs[2].Sections.Length 3 "explicit replacement GC"
              // Trunk at depth 0
              Expect.equal gcs[3].Sections.Length 3 "trunk continued with 3 sections"
              Expect.equal trace.PrimitiveDepths [| 1; 1; 1; 0 |] "openDepth recorded per GC"
          }

          test "unbalanced GC warnings: unmatched EndGC, nested StartGC, unclosed StartGC in branch and at EOF" {
              let _, wsEnd = draw "axiom: EndGC EndGC;"
              Expect.equal (wsEnd |> List.map _.Code) [ Codes.UnbalancedGC ] "unmatched EndGC warns once"

              let gNested, wsNested = draw "axiom: StartGC F StartGC F EndGC;"
              Expect.equal (wsNested |> List.map _.Code) [ Codes.UnbalancedGC ] "nested StartGC warns once"
              Expect.equal (gcsOf gNested |> List.exactlyOne).Sections.Length 3 "nested StartGC ignored"

              let gFork2, wsFork2 = draw "axiom: StartGC F [ + F StartGC F ] F EndGC;"
              Expect.equal (wsFork2 |> List.map _.Code) [ Codes.UnbalancedGC ] "StartGC after 2 sections on fork warns once"
              Expect.equal (gcsOf gFork2).Length 2 "both fork and trunk still emitted"

              let gUnclosedBranch, wsUnclosedBranch = draw "axiom: [ StartGC F F ] F;"
              Expect.equal (wsUnclosedBranch |> List.map _.Code) [ Codes.UnbalancedGC ] "unclosed StartGC in branch"
              Expect.isEmpty (gcsOf gUnclosedBranch) "unclosed explicit GC dropped"
              Expect.equal (segments gUnclosedBranch).Length 1 "outer segment still drawn"

              let gUnclosedEof, wsUnclosedEof = draw "axiom: StartGC F F;"
              Expect.equal (wsUnclosedEof |> List.map _.Code) [ Codes.UnbalancedGC ] "unclosed StartGC at EOF"
              Expect.isEmpty (gcsOf gUnclosedEof) "dropped at EOF"
          }

          test "mid-GC color switch sets outgoing span color" {
              let g, ws = draw "axiom: StartGC F '(1) F '(2) F EndGC;"
              Expect.isEmpty ws ""
              let gc = gcsOf g |> List.exactlyOne
              Expect.equal (gc.Sections |> List.map _.Color) [ 0; 1; 2; 2 ] "section colors match outgoing spans"
          }

          test "GC spans consume MaxPrimitives budget (RP0207)" {
              let m, _ = compileOk "axiom: F StartGC F F EndGC;"
              Expect.isOk (Pipeline.runWith { Limits.defaults with MaxPrimitives = Some 3 } m) "1 seg + 2 GC spans = 3"

              match Pipeline.runWith { Limits.defaults with MaxPrimitives = Some 2 } m with
              | Error [ d ] -> Expect.equal d.Code Codes.PrimitiveLimitExceeded "RP0207 at limit 2"
              | r -> failtestf "expected RP0207, got %A" r
          }

          test "extra parameters on GC modules emit RP0302 and ignore unused non-finite args" {
              let g, ws = draw "axiom: ContourCup StartGC(log(0)) F ContourCup(0.4, log(0)) F EndGC(1);"
              Expect.equal (gcsOf g).Length 1 "GC still emitted"
              Expect.equal (ws |> List.map _.Code) [ Codes.ExtraTurtleParameters; Codes.ExtraTurtleParameters; Codes.ExtraTurtleParameters ] "RP0302 per shape"
          } ]

let private abopCh8 =
    let closeTol (eps: float) (a: Vec3) (b: Vec3) =
        abs (a.X - b.X) <= eps && abs (a.Y - b.Y) <= eps && abs (a.Z - b.Z) <= eps

    let elongatingSrc (n: int) (angle: float) (r: float) =
        $"settings {{ derivations = %d{n}; angle = %.17g{angle}; }}\n\
          let R = %.17g{r};\n\
          axiom: A;\n\
          A -> F(1) [ + A ] [ - A ] F(1) A;\n\
          F(a) -> F(a * R);"

    let decreasingSrc (n: int) (angle: float) (r: float) =
        $"settings {{ derivations = %d{n}; angle = %.17g{angle}; }}\n\
          let R = %.17g{r};\n\
          axiom: A(1);\n\
          A(s) -> F(s) [ + A(s / R) ] [ - A(s / R) ] F(s) A(s / R);"

    /// Extracts the rigid 3D transformation M(mu1): q -> P1 + q.X * (-L1) + q.Y * H1 + q.Z * U1
    /// induced by interpreting `mu1` from the initial turtle state (ABOP Eq 8.4, p. 183).
    let transformOf (mu1: string) : Vec3 -> Vec3 =
        // Probe the final turtle pose black-box via three unit segments along H1, -L1, and U1.
        let baseCount = draw $"axiom: %s{mu1};" |> fst |> segments |> List.length
        let probed = draw $"axiom: %s{mu1} [ F(1) ] [ -(90) F(1) ] [ ^(90) F(1) ];" |> fst |> segments
        let probes = probed |> List.skip baseCount

        match probes with
        | [ (p1, pH); (_, pNegL); (_, pU) ] ->
            let h1 = pH - p1
            let negL1 = pNegL - p1
            let u1 = pU - p1
            fun (q: Vec3) -> p1 + q.X * negL1 + q.Y * h1 + q.Z * u1
        | other -> failtestf "expected 3 pose probe segments, got %A" other

    testList
        "ABOP Ch 8 fractals"
        [ test "Eq (8.1) <-> Eq (8.2) scale equivalence across dyadic, non-dyadic, and edge cases" {
              // Edge case n = 0: both emit empty geometry.
              Expect.isEmpty (draw (elongatingSrc 0 45.0 2.0) |> fst) "n = 0 elongating is empty"
              Expect.isEmpty (draw (decreasingSrc 0 45.0 2.0) |> fst) "n = 0 decreasing is empty"

              let cases =
                  [ // Dyadic R = 2 (Fig 5.11a / Fig 8.5): exact power-of-2 scaling
                    2.0, 45.0, [ 1..6 ], 1e-12
                    // Non-dyadic 1/R or R and non-45° angle: tests float drift under repeated *R vs /R
                    1.5, 37.5, [ 1..5 ], 1e-10
                    1.36, 60.0, [ 1..5 ], 1e-10
                    // Edge case R = 1: identical unscaled geometry
                    1.0, 45.0, [ 1..4 ], 1e-12 ]

              for r, angle, steps, relTol in cases do
                  for n in steps do
                      let segsA = draw (elongatingSrc n angle r) |> fst |> segments
                      let segsB = draw (decreasingSrc n angle r) |> fst |> segments
                      let expectedCount = pown 3 n - 1
                      Expect.equal segsA.Length expectedCount $"Eq (8.1) segment count for R=%g{r}, n=%d{n}"
                      Expect.equal segsB.Length expectedCount $"Eq (8.2) segment count for R=%g{r}, n=%d{n}"

                      let scale = pown r (n - 1)
                      let tol = relTol * max 1.0 scale

                      for (a0, a1), (b0, b1) in List.zip segsA segsB do
                          Expect.isTrue
                              (closeTol tol a0 (scale * b0) && closeTol tol a1 (scale * b1))
                              $"R=%g{r}, angle=%g{angle}, n=%d{n}: %A{(a0, a1)} vs scale*%A{(b0, b1)}"

                      // Main-axis height of Eq (8.2) equals the finite geometric series 2 * sum_{k=0}^{n-1} R^-k.
                      let maxY = segsB |> List.collect (fun (p0, p1) -> [ p0.Y; p1.Y ]) |> List.max

                      let expectedHeight =
                          if r = 1.0 then
                              2.0 * float n
                          else
                              2.0 * (1.0 - pown (1.0 / r) n) / (1.0 - 1.0 / r)

                      Expect.floatClose
                          (Accuracy.veryHigh)
                          maxY
                          expectedHeight
                          $"Eq (8.2) height for R=%g{r}, n=%d{n}"
          }

          test "checked-in fig8-5a and fig8-5b examples are exact 2^(n-1) scaled copies" {
              let dir = System.IO.Path.Combine(__SOURCE_DIRECTORY__, "../../examples")
              let srcA = System.IO.File.ReadAllText(System.IO.Path.Combine(dir, "fig8-5a-elongating-leaf.rp"))
              let srcB = System.IO.File.ReadAllText(System.IO.Path.Combine(dir, "fig8-5b-decreasing-leaf.rp"))
              let mA, wsA = compileOk srcA
              let mB, wsB = compileOk srcB
              Expect.isEmpty wsA "fig8-5a compiles cleanly"
              Expect.isEmpty wsB "fig8-5b compiles cleanly"
              Expect.equal mA.Settings.Derivations mB.Settings.Derivations "same derivation count"

              let n = mA.Settings.Derivations
              let outA = Pipeline.run mA |> Expect.wantOk <| "run 8-5a"
              let outB = Pipeline.run mB |> Expect.wantOk <| "run 8-5b"
              Expect.isEmpty outA.Warnings "fig8-5a draws with no warnings"
              Expect.isEmpty outB.Warnings "fig8-5b draws with no warnings"
              let segsA = segments outA.Geometry
              let segsB = segments outB.Geometry

              Expect.equal segsA.Length (pown 3 n - 1) "3^n - 1 segments in 8-5a"
              Expect.equal segsB.Length (pown 3 n - 1) "3^n - 1 segments in 8-5b"

              let scale = pown 2.0 (n - 1)

              for (a0, a1), (b0, b1) in List.zip segsA segsB do
                  Expect.isTrue
                      (closeTol 1e-11 a0 (scale * b0) && closeTol 1e-11 a1 (scale * b1))
                      $"8-5a vs 8-5b segment mismatch: %A{(a0, a1)} vs %A{(scale * b0, scale * b1)}"

              let maxYB = segsB |> List.collect (fun (p0, p1) -> [ p0.Y; p1.Y ]) |> List.max
              let expectedHeight = 2.0 * (1.0 - pown 0.5 n) / 0.5
              Expect.floatClose Accuracy.veryHigh maxYB expectedHeight "8-5b finite geometric-series height"
          }

          test "Eq (8.5) / p. 185 IFS contractions T1, T2, T3 reconstruct A_n(s) from A_{n-1}(s)" {
              for r, delta, s in [ 2.0, 45.0, 1.0; 1.5, 35.0, 1.25 ] do
                  let struct (sn, cs) = Builtins.sinCosDeg delta
                  let invR = 1.0 / r
                  // Exact ABOP p. 185 row-vector affine contractions T1 (+delta), T2 (-delta), T3 (axial).
                  let t1 (p: Vec3) = v (invR * (p.X * cs - p.Y * sn)) (invR * (p.X * sn + p.Y * cs) + s) p.Z
                  let t2 (p: Vec3) = v (invR * (p.X * cs + p.Y * sn)) (invR * (-p.X * sn + p.Y * cs) + s) p.Z
                  let t3 (p: Vec3) = v (invR * p.X) (invR * p.Y + 2.0 * s) p.Z
                  let mapSegs f segs = segs |> List.map (fun (a, b) -> f a, f b)

                  let runS n =
                      let src =
                          $"settings {{ derivations = %d{n}; angle = %.17g{delta}; }}\n\
                            let R = %.17g{r};\n\
                            axiom: A(%.17g{s});\n\
                            A(x) -> F(x) [ + A(x / R) ] [ - A(x / R) ] F(x) A(x / R);"

                      draw src |> fst |> segments

                  for n in 1..4 do
                      let prev = runS (n - 1)
                      let cur = runS n

                      let reconstructed =
                          [ v 0.0 0.0 0.0, v 0.0 s 0.0 ]
                          @ mapSegs t1 prev
                          @ mapSegs t2 prev
                          @ [ v 0.0 s 0.0, v 0.0 (2.0 * s) 0.0 ]
                          @ mapSegs t3 prev

                      Expect.equal cur.Length reconstructed.Length $"n=%d{n} segment count"

                      for (c0, c1), (r0, r1) in List.zip cur reconstructed do
                          Expect.isTrue
                              (closeTol 1e-11 c0 r0 && closeTol 1e-11 c1 r1)
                              $"Eq (8.5) mismatch at R=%g{r}, n=%d{n}: %A{(c0, c1)} vs %A{(r0, r1)}"
          }

          test "Eq (8.4) / Fig 8.6: J(mu1 mu2) = J(mu1) U J(mu2) M(mu1) in 2D and 3D" {
              // Exact ABOP Fig 8.6 words (p. 183): mu1 = F(1) -(45), mu2 = [-(45) F(0.5)] F(0.5).
              let mu1 = "F(1) -(45)"
              let mu2 = "[ -(45) F(0.5) ] F(0.5)"
              let combined = draw $"axiom: %s{mu1} %s{mu2};" |> fst |> segments
              let segs1 = draw $"axiom: %s{mu1};" |> fst |> segments
              let segs2 = draw $"axiom: %s{mu2};" |> fst |> segments
              let m1 = transformOf mu1
              let expected = segs1 @ (segs2 |> List.map (fun (a, b) -> m1 a, m1 b))

              Expect.equal combined.Length expected.Length "Fig 8.6 segment count"

              for (a0, a1), (e0, e1) in List.zip combined expected do
                  Expect.isTrue (close a0 e0 && close a1 e1) $"Fig 8.6 Eq (8.4): %A{(a0, a1)} vs %A{(e0, e1)}"

              // Also check exact closed-form Fig 8.6 coordinates:
              // seg 0: (0,0) -> (0,1); seg 1: (0,1) -> (0.5, 1) (turned -90° total);
              // seg 2: (0,1) -> (sqrt(2)/4, 1 + sqrt(2)/4) (turned -45°).
              let s45 = 0.5 * sqrt 0.5

              match combined with
              | [ (p00, p01); (p10, p11); (p20, p21) ] ->
                  Expect.isTrue (close p00 (v 0.0 0.0 0.0) && close p01 (v 0.0 1.0 0.0)) "mu1 vertical stem"
                  Expect.isTrue (close p10 (v 0.0 1.0 0.0) && close p11 (v 0.5 1.0 0.0)) "Fig 8.6 horizontal branch"
                  Expect.isTrue (close p20 (v 0.0 1.0 0.0) && close p21 (v s45 (1.0 + s45) 0.0)) "Fig 8.6 45-deg tip"
              | other -> failtestf "expected 3 segments for Fig 8.6, got %A" other

              // Full 3D generalization with turns, pitches, rolls, branches, moves, and polygons in both words.
              let mu1_3d = "F(1.2) +(30) &(25) /(40) [ +(60) F(0.4) ] { . f(0.2) +(90) f(0.2) } f(0.5)"
              let mu2_3d = "[ -(35) ^(20) F(0.7) ] F(0.8) \\(50) { . f(0.3) +(90) f(0.3) } F(0.3)"
              let gCombined = draw $"axiom: %s{mu1_3d} %s{mu2_3d};" |> fst
              let g1 = draw $"axiom: %s{mu1_3d};" |> fst
              let g2 = draw $"axiom: %s{mu2_3d};" |> fst
              let m3d = transformOf mu1_3d

              let expSegs3d = segments g1 @ (segments g2 |> List.map (fun (a, b) -> m3d a, m3d b))
              let actSegs3d = segments gCombined
              Expect.equal actSegs3d.Length expSegs3d.Length "3D Eq (8.4) segment count"

              for (a0, a1), (e0, e1) in List.zip actSegs3d expSegs3d do
                  Expect.isTrue (close a0 e0 && close a1 e1) $"3D Eq (8.4) segment: %A{(a0, a1)} vs %A{(e0, e1)}"

              let expPolys3d = polygonsOf g1 @ (polygonsOf g2 |> List.map (List.map m3d))
              let actPolys3d = polygonsOf gCombined
              Expect.equal actPolys3d.Length expPolys3d.Length "3D Eq (8.4) polygon count"

              for ap, ep in List.zip actPolys3d expPolys3d do
                  expectVertices ep ap
          } ]

[<Tests>]
let tests =
    testList
        "Turtle"
        [ test "square: F-F-F-F" {
              let g, _ = draw "axiom: F-F-F-F;"
              expectPath g [ v 0 0 0; v 0 1 0; v 1 1 0; v 1 0 0; v 0 0 0 ]
          }

          test "+ turns counter-clockwise" {
              let g, _ = draw "axiom: +F;"
              expectPath g [ v 0 0 0; v -1 0 0 ]
          }

          test "parameters override step and angle" {
              let g, _ = draw "axiom: F(2) +(90) F(3);"
              expectPath g [ v 0 0 0; v 0 2 0; v -3 2 0 ]
          }

          test "settings: step and angle" {
              let g, _ = draw "settings { step = 2; angle = 45; }\naxiom: + + F;"
              expectPath g [ v 0 0 0; v -2 0 0 ]
          }

          test "f moves without drawing" {
              let g, _ = draw "axiom: f F;"
              expectPath g [ v 0 1 0; v 0 2 0 ]
          }

          test "| turns around" {
              let g, _ = draw "axiom: F | F;"
              expectPath g [ v 0 0 0; v 0 1 0; v 0 0 0 ]
          }

          test "& pitches down, toward -U" {
              let g, _ = draw "axiom: &F;"
              expectPath g [ v 0 0 0; v 0 0 -1 ]
          }

          test "^ pitches up" {
              let g, _ = draw "axiom: ^F;"
              expectPath g [ v 0 0 0; v 0 0 1 ]
          }

          test "\\ rolls left: L goes toward +U (cpfg's direction)" {
              // After rolling left 90°, L = U0 = (0,0,1); turning left then heads there.
              let g, _ = draw "axiom: \\ + F;"
              expectPath g [ v 0 0 0; v 0 0 1 ]
          }

          test "/ rolls right: L goes toward -U, as cpfg's / does" {
              // cpfg starts with U = (0,0,-1) and its / turns L toward that U: -Z, as here.
              let g, _ = draw "axiom: / + F;"
              expectPath g [ v 0 0 0; v 0 0 -1 ]
          }

          test "roll direction: a divergence spiral winds like cpfg's (ABOP Fig 2.6)" {
              // Fig 2.6's trunk: a branch pitched down with &, then /(137.5) before the next.
              // cpfg puts the second branch on +X (seen from +Z); the book's figure agrees.
              let g, _ = draw "axiom: [ & F ] / (137.5) [ & F ];"

              match segments g with
              | [ (_, first); (_, second) ] ->
                  Expect.isTrue (close first (v 0 0 -1)) $"first branch away from the viewer: %A{first}"
                  Expect.isGreaterThan second.X 0.5 $"second branch to the right: %A{second}"
              | s -> failtestf "unexpected %A" s
          }

          test "brackets save and restore the state" {
              let g, _ = draw "axiom: F[+F]F;"

              match segments g with
              | [ (_, a); (b0, b); (c0, c) ] ->
                  Expect.isTrue (close a (v 0 1 0)) ""
                  Expect.isTrue (close b0 (v 0 1 0) && close b (v -1 1 0)) "branch"
                  Expect.isTrue (close c0 (v 0 1 0) && close c (v 0 2 0)) "back on the main axis"
              | s -> failtestf "unexpected %A" s
          }

          test "other modules are ignored" {
              let g, _ = draw "axiom: X F Y(1) Z;"
              Expect.equal (List.length g) 1 ""
          }

          test "query modules ?P and ?H are silently ignored by Turtle.interpret with zero warnings and bit-identical kinematics" {
              let g, ws = draw "axiom: F(1) ?P(0, 1, 0) ?H(0, 1, 0) +(90) F(2) ?P(-2, 1, 0);"
              Expect.isEmpty ws "no warnings from ?P/?H"
              Expect.equal (segments g |> List.length) 2 "only the two F segments"

              let s0 = Turtle.initialState defaultSettings
              let k0 = Turtle.initialKinematicState
              let tHat = Turtle.normalizeTropism (Vec3.create 0.3 -1.0 0.2)

              let s1 =
                  s0
                  |> Turtle.turn 37.5
                  |> Turtle.pitch 22.0
                  |> Turtle.roll -48.5
                  |> Turtle.rollToHorizontal
                  |> Turtle.bend tHat 0.25

              let k1 =
                  k0
                  |> Turtle.turnKinematic 37.5
                  |> Turtle.pitchKinematic 22.0
                  |> Turtle.rollKinematic -48.5
                  |> Turtle.rollToHorizontalKinematic
                  |> Turtle.bendKinematic tHat 0.25

              Expect.equal k1.P s1.P "P bit-identical"
              Expect.equal k1.H s1.H "H bit-identical"
              Expect.equal k1.L s1.L "L bit-identical"
              Expect.equal k1.U s1.U "U bit-identical"
          }

          test "! tapers width; !(w) sets it" {
              let g, _ = draw "settings { width = 10; }\naxiom: F ! F ! ! F !(3) F;"

              let widths =
                  g
                  |> List.map (function
                      | Segment(_, _, w, _) -> w
                      | _ -> nan)

              Expect.sequenceEqual (widths |> List.map (fun w -> System.Math.Round(w, 9))) [ 10.0; 7.0; 3.43; 3.0 ] ""
          }

          test "taper changes the decrement" {
              let g, _ = draw "settings { taper = 50; }\naxiom: ! F;"

              match g with
              | [ Segment(_, _, w, _) ] -> Expect.equal w 0.5 ""
              | _ -> failtest "one segment expected"
          }

          test "' increments the color; '(c) sets it" {
              let g, _ = draw "axiom: F ' F '(5) F;"

              let colors =
                  g
                  |> List.map (function
                      | Segment(_, _, _, c) -> c
                      | _ -> -1)

              Expect.equal colors [ 0; 1; 5 ] ""
          }

          test "polygon from f moves" {
              let g, _ = draw "axiom: {.f+f+f};"

              match g with
              | [ Polygon(vs, 0) ] ->
                  Expect.equal (List.length vs) 4 ""
                  Expect.isTrue (List.forall2 close vs [ v 0 0 0; v 0 1 0; v -1 1 0; v -1 0 0 ]) $"%A{vs}"
              | _ -> failtestf "unexpected %A" g
          }

          test "F inside a polygon draws and adds a vertex" {
              let g, _ = draw "axiom: {.F+F};"

              match g with
              | [ Segment _; Segment _; Polygon(vs, _) ] -> Expect.equal (List.length vs) 3 ""
              | _ -> failtestf "unexpected %A" g
          }

          test "brackets inside a polygon keep the vertex list" {
              let g, _ = draw "axiom: {.f[+f]f};"

              match g with
              | [ Polygon(vs, _) ] -> Expect.equal (List.length vs) 4 ""
              | _ -> failtestf "unexpected %A" g
          }

          test "nested polygons" {
              let g, _ = draw "axiom: {.f{.f+f}f};"

              match g with
              | [ Polygon(inner, _); Polygon(outer, _) ] ->
                  Expect.equal (List.length inner) 3 ""
                  Expect.equal (List.length outer) 3 ""
              | _ -> failtestf "unexpected %A" g
          }

          test "extra parameters: one warning per module shape" {
              let _, warnings = draw "axiom: F(1,2) F(1,2) F(3,4);"

              match warnings with
              | [ w ] -> Expect.equal w.Code Codes.ExtraTurtleParameters ""
              | ws -> failtestf "unexpected:\n%s" (formatDiags ws)
          }

          test "3D Hilbert curve (Fig 1.19) visits every point of a 4x4x4 cube" {
              let src =
                  System.IO.File.ReadAllText(System.IO.Path.Combine(__SOURCE_DIRECTORY__, "../../examples/hilbert-3d.rp"))

              let g, _ = draw src

              let points =
                  segments g
                  |> List.collect (fun (a, b) -> [ a; b ])
                  |> List.map (fun p -> round p.X, round p.Y, round p.Z)
                  |> List.distinct

              let extent f =
                  points |> List.map f |> List.distinct |> List.length

              Expect.equal (List.length g) 63 "segments"
              Expect.equal (List.length points) 64 "distinct points: the curve never revisits a point"
              Expect.equal (extent (fun (x, _, _) -> x), extent (fun (_, y, _) -> y), extent (fun (_, _, z) -> z)) (4, 4, 4) ""
          }

          test "non-finite turtle parameter" {
              Expect.equal (drawError "axiom: +(log(0))F;").Code Codes.InvalidGeometry ""
          }

          test "position overflow" {
              Expect.equal (drawError "axiom: F(1e308) F(1e308);").Code Codes.InvalidGeometry ""
          }

          test "negative width" {
              Expect.equal (drawError "axiom: !(-1) F;").Code Codes.InvalidGeometry ""
          }

          test "non-finite default is checked when consumed" {
              // The pop would hide the NaN frame; the consumed angle must still be finite.
              Expect.equal (drawError "settings { angle = exp(1000); }\naxiom: [+]F;").Code Codes.InvalidGeometry ""
              Expect.equal (drawError "settings { step = exp(1000); }\naxiom: F;").Code Codes.InvalidGeometry ""
          }

          test "unused parameters may be non-finite" {
              let g, warnings = draw "axiom: |(log(0)) F(1, log(0));"
              Expect.equal (List.length g) 1 ""
              Expect.equal (warnings |> List.map _.Code) [ Codes.ExtraTurtleParameters; Codes.ExtraTurtleParameters ] ""
          }

          test "initial width from an override is checked" {
              let m, _ = compileOk "axiom: F;"
              let m = { m with Settings = { m.Settings with Width = -1.0 } }

              match Pipeline.run m with
              | Error [ d ] -> Expect.equal d.Code Codes.InvalidGeometry ""
              | r -> failtestf "expected an error, got %A" r
          }

          test "huge angles keep the frame orthonormal" {
              Expect.floatClose Accuracy.high (Builtins.cosDeg 1e20) (Builtins.cosDeg (1e20 % 360.0)) ""

              let g, _ = draw "settings { angle = 1e20; }\naxiom: +F;"

              match segments g with
              | [ (p0, p1) ] ->
                  let d = p1 - p0
                  Expect.floatClose Accuracy.high (dot d d) 1.0 "unit step"
              | s -> failtestf "unexpected %A" s
          }

          test "color indices: truncate toward zero, then saturate" {
              let colors src =
                  draw src
                  |> fst
                  |> List.map (function
                      | Segment(_, _, _, c) -> c
                      | _ -> failtest "segments only")

              Expect.equal (colors "axiom: '(1e20) F '(2147483648) F '(-1e20) F;") [ System.Int32.MaxValue; System.Int32.MaxValue; System.Int32.MinValue ] "saturation"
              Expect.equal (colors "axiom: '(-1.7) F '(2.9) F;") [ -1; 2 ] "truncation toward zero"
              Expect.equal (colors "axiom: '(2147483647) ' F;") [ System.Int32.MaxValue ] "bare ' saturates at the top"
          }

          test "extra-parameter warnings: per name and arity" {
              let _, warnings = draw "axiom: F(1,2) F(1,2,3) |(1) |(1);"
              Expect.equal (warnings |> List.map _.Code) (List.replicate 3 Codes.ExtraTurtleParameters) ""
          }

          test "unbalanced polygon warnings" {
              let _, warnings = draw "axiom: } {f;"
              Expect.equal (warnings |> List.map _.Code) [ Codes.UnbalancedPolygon; Codes.UnbalancedPolygon ] ""
          }

          testList
              "budgets"
              [ test "segment primitive limit boundary" {
                    let m, _ = compileOk "axiom: F F F;"

                    Expect.isOk (Pipeline.runWith { Limits.defaults with MaxPrimitives = Some 3 } m) "exact limit succeeds"

                    match Pipeline.runWith { Limits.defaults with MaxPrimitives = Some 2 } m with
                    | Error [ d ] -> Expect.equal d.Code Codes.PrimitiveLimitExceeded "RP0207"
                    | r -> failtestf "expected RP0207, got %A" r
                }

                test "polygons count toward primitive limit" {
                    let m, _ = compileOk "axiom: { f f f } { f f f };"

                    Expect.isOk (Pipeline.runWith { Limits.defaults with MaxPrimitives = Some 2 } m) "2 polygons allowed"

                    match Pipeline.runWith { Limits.defaults with MaxPrimitives = Some 1 } m with
                    | Error [ d ] -> Expect.equal d.Code Codes.PrimitiveLimitExceeded "RP0207"
                    | r -> failtestf "expected RP0207, got %A" r
                }

                test "segments and polygons share the primitive budget" {
                    // F (1) + { F (2) F (3) } (4) = 4 primitives
                    let m, _ = compileOk "axiom: F { F F };"

                    Expect.isOk (Pipeline.runWith { Limits.defaults with MaxPrimitives = Some 4 } m) "4 primitives allowed"

                    match Pipeline.runWith { Limits.defaults with MaxPrimitives = Some 3 } m with
                    | Error [ d ] -> Expect.equal d.Code Codes.PrimitiveLimitExceeded "RP0207"
                    | r -> failtestf "expected RP0207, got %A" r
                }

                test "non-drawing symbols do not consume primitive budget" {
                    let m, _ = compileOk "axiom: + - f f [ + f ] F;"

                    match Pipeline.runWith { Limits.defaults with MaxPrimitives = Some 1 } m with
                    | Ok o -> Expect.equal o.Geometry.Length 1 "only F emitted a primitive"
                    | Error ds -> failtestf "unexpected error:\n%s" (formatDiags ds)
                }

                test "zero and negative primitive limits in Core API" {
                    let noPrims, _ = compileOk "axiom: + f;"
                    let oneSeg, _ = compileOk "axiom: F;"
                    let zeroLimit = { Limits.defaults with MaxPrimitives = Some 0 }
                    let negLimit = { Limits.defaults with MaxPrimitives = Some -1 }

                    Expect.isOk (Pipeline.runWith zeroLimit noPrims) "0 primitives fits in 0"

                    match Pipeline.runWith zeroLimit oneSeg with
                    | Error [ d ] -> Expect.equal d.Code Codes.PrimitiveLimitExceeded "segment fails at limit 0"
                    | r -> failtestf "expected RP0207, got %A" r

                    match Pipeline.runWith negLimit noPrims with
                    | Error [ d ] -> Expect.equal d.Code Codes.PrimitiveLimitExceeded "negative fails on empty geometry"
                    | r -> failtestf "expected RP0207, got %A" r
                }

                test "Limits.unlimited disables primitive budget" {
                    let m, _ = compileOk "settings { derivations = 4; }\naxiom: F;\nF -> F F;"
                    Expect.isOk (Pipeline.runWith Limits.unlimited m) "unlimited"
                } ]

          testList
              "v0.3 surfaces (~H)"
              [ let sampleSurface =
                    let pts =
                        [ for i in 0..3 do
                              for j in 0..3 -> $"%g{float j / 3.0} %g{float i / 3.0} 0" ]
                        |> String.concat "\n"

                    $"""0 1 0 1 0 0
CONTACT POINT: 0 0 0
END POINT: 0 1 0
HEADING: 0 1 0
UP: 0 0 1
SIZE: 1
p0
%s{pts}
"""

                let multiPatchSurface =
                    let pts =
                        [ for i in 0..3 do
                              for j in 0..3 -> $"%g{float j / 3.0} %g{float i / 3.0} 0" ]
                        |> String.concat "\n"

                    $"""0 1 0 1 0 0
CONTACT POINT: 0 0 0
END POINT: 0 1 0
HEADING: 0 1 0
UP: 0 0 1
SIZE: 1
p0
B: p1
%s{pts}
p1
A: p0
%s{pts}
p2
%s{pts}
"""

                let compileWithSurfaces (files: Map<string, string>) (src: string) =
                    let m, _ = compileOk src

                    let reader path =
                        match files.TryFind path with
                        | Some txt -> Ok txt
                        | None -> Error $"not found: %s{path}"

                    Pipeline.loadSurfaces reader m

                test "Pipeline.loadSurfaces loads .s files and reports RP0208 on missing or malformed .s" {
                    let m, _ = compileOk "include L = \"leaf.s\";\naxiom: ~L;"

                    match Pipeline.loadSurfaces (fun _ -> Error "missing") m with
                    | Error [ d ] ->
                        Expect.equal d.Code Codes.SurfaceLoadError "RP0208"
                        Expect.equal d.Pos (Some { Line = 1; Column = 1 }) "at include pos"
                    | r -> failtestf "expected RP0208, got %A" r

                    match Pipeline.loadSurfaces (fun _ -> Ok "bad") m with
                    | Error [ d ] -> Expect.equal d.Code Codes.SurfaceLoadError "RP0208 parse"
                    | r -> failtestf "expected RP0208, got %A" r
                }

                test "~H scale arities 0, 1, 2, 3, >3 and negative/zero allowed" {
                    let m, _ =
                        compileWithSurfaces
                            (Map.ofList [ "leaf.s", sampleSurface ])
                            "include L = \"leaf.s\";\naxiom: ~L ~L(2) ~L(2, 3) ~L(-1, 2, 0) ~L(1, 2, 3, exp(1000)) ~L(1, 2, 3, 4);"
                        |> Expect.wantOk
                        <| "load"

                    let o = Pipeline.run m |> Expect.wantOk <| "run"
                    // Two calls with 4 args -> one RP0302 warning.
                    Expect.equal (o.Warnings |> List.map _.Code) [ Codes.ExtraTurtleParameters ] "one warning per (name, argCount)"

                    let scales =
                        o.Geometry
                        |> List.choose (function
                            | Surface inst -> Some inst.Scale
                            | _ -> None)

                    Expect.equal
                        scales
                        [ v 1 1 1; v 2 2 2; v 2 3 1; v -1 2 0; v 1 2 3; v 1 2 3 ]
                        "scales"
                }

                test "~H non-finite consumed scale raises RP0205" {
                    let m, _ =
                        compileWithSurfaces
                            (Map.ofList [ "leaf.s", sampleSurface ])
                            "include L = \"leaf.s\";\naxiom: ~L(1, exp(1000));"
                        |> Expect.wantOk
                        <| "load"

                    match Pipeline.run m with
                    | Error [ d ] -> Expect.equal d.Code Codes.InvalidGeometry "RP0205"
                    | r -> failtestf "expected RP0205, got %A" r
                }

                test "~H uses frame (-L, H, U) without altering turtle pose" {
                    let m, _ =
                        compileWithSurfaces
                            (Map.ofList [ "leaf.s", sampleSurface ])
                            "include L = \"leaf.s\";\naxiom: +(90) F(2) '(3) ~L F(1);"
                        |> Expect.wantOk
                        <| "load"

                    let o = Pipeline.run m |> Expect.wantOk <| "run"

                    match o.Geometry with
                    | [ Segment(_, _, _, 0); Surface inst; Segment(p0, p1, _, 3) ] ->
                        Expect.isTrue (close inst.Origin (v -2 0 0)) "origin at turtle P"
                        // After +(90): H = (-1, 0, 0), L = (0, -1, 0), U = (0, 0, 1).
                        Expect.isTrue (close inst.AxisX (v 0 1 0)) "AxisX = -L"
                        Expect.isTrue (close inst.AxisY (v -1 0 0)) "AxisY = H"
                        Expect.isTrue (close inst.AxisZ (v 0 0 1)) "AxisZ = U"
                        Expect.equal inst.Color 3 "turtle color"
                        Expect.isTrue (close p0 (v -2 0 0) && close p1 (v -3 0 0)) "turtle pose unchanged"
                    | g -> failtestf "unexpected geometry %A" g
                }

                test "undeclared ~ warns RP0306 once per drawing and leaves following symbol unconsumed" {
                    let m, _ = compileOk "axiom: ~ F ~ [ F ] ~;"
                    let o = Pipeline.run m |> Expect.wantOk <| "run"
                    Expect.equal (o.Warnings |> List.map _.Code) [ Codes.UndeclaredSurface ] "one RP0306"
                    Expect.equal (segments o.Geometry |> List.length) 2 "both Fs still drawn"
                }

                test "surface counts max 1 patches.Length toward MaxPrimitives (RP0207)" {
                    let m, _ =
                        compileWithSurfaces
                            (Map.ofList [ "m.s", multiPatchSurface ])
                            "include M = \"m.s\";\naxiom: F ~M;"
                        |> Expect.wantOk
                        <| "load"

                    // 1 segment + 3 patches = 4 primitive budget.
                    Expect.isOk (Pipeline.runWith { Limits.defaults with MaxPrimitives = Some 4 } m) "budget 4 passes"

                    match Pipeline.runWith { Limits.defaults with MaxPrimitives = Some 3 } m with
                    | Error [ d ] -> Expect.equal d.Code Codes.PrimitiveLimitExceeded "budget 3 fails RP0207"
                    | r -> failtestf "expected RP0207, got %A" r
                } ]

          testProperty "rotations keep the frame orthonormal and right-handed" frameStaysOrthonormal
          v02
          v03GC
          abopCh8 ]
