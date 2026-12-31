module RubberPlant.Tests.ParserTests

open Expecto
open RubberPlant
open RubberPlant.Ast
open RubberPlant.Tests.TestUtil

let axiomText src = parseOk $"axiom: %s{src};" |> axiomOf |> showActual

/// Every complete example in docs/language.md must parse.
let specExamples =
    [ "Koch island (§1)",
      """
(* Quadratic Koch island *)
settings {
  derivations = 3;
  angle = 90;
}

axiom: F-F-F-F;
F -> F-F+F+F F-F-F+F;          (* book: F-F+F+FF-F-F+F *)
"""

      "Fig 1.26 plant with flowers (§1)",
      """
settings { derivations = 5; angle = 18; }

axiom: plant;
plant     -> internode + [ plant + flower ] - - //
             [ - - leaf ] internode [ + + leaf ] -
             [ plant flower ] + + plant flower;
internode -> F seg [ // & & leaf ] [ // ^ ^ leaf ] F seg;
seg       -> seg F seg;
leaf      -> [ ' { +f-f f-f+ | +f-f f-f } ];
flower    -> [ & & & pedicel / wedge //// wedge ////
             wedge //// wedge //// wedge ];
pedicel   -> F F;
wedge     -> [ ^F ] [ { & & & & -f+f | -f+f } ];
"""

      "rule examples (§3.4)",
      """
F -> F[+F]F[-F]F;                        (* D0L *)
b < a -> b;                              (* 1L, left context *)
Fu < Fa > Fa -> Fu;                      (* 2L, multi-letter names *)
* < + > * -> -;                          (* wildcard contexts *)
B(0) -> C;                               (* literal pattern *)
A(_, y) -> A(1, y);                      (* wildcard pattern *)

A(t) : when t > 5 -> B(t+1);             (* one guard *)
A(x, y) :
    when y <= 3 -> A(x*2, x+y)
    when y <= 9 -> A(x, y-1)
    else        -> B(x) A(x/y, 0);
A(x) < B(y) > C(z) : when x+y+z > 10 -> E((x+y)/2) F((y+z)/2);

F :                                      (* stochastic (no else: branches unguarded) *)
    weight 1 -> F[+F]F[-F]F
    weight 1 -> F[+F]F
    weight 1 -> F[-F]F;
A(t) :                                   (* guarded + weighted *)
    when t > 3 weight 2 -> B(t)
    when t > 3 weight 1 -> C(t)
    else                -> A(t+1);

Fl as F;                                 (* interpretation *)
leaf(s) :
    when s < 1 as F
    else       as [ { +f-f f-f+ } ];
"""

      "dragon curve (§4.6)",
      """
axiom: Fl;
Fl -> Fl + Fr +;
Fr -> - Fl - Fr;
Fl as F;
Fr as F;
"""

      "interpretation with state (§4.6)",
      """
leaf(age) :
    when age < 3 as F(0.5)                         (* young leaf: short stub *)
    else         as [ { +f-f f-f+ | +f-f f-f } ];  (* mature leaf: polygon *)
"""

      "non-iterated interpretation (§4.6)",
      """
A as B;
B as F;
"""

      "L-system 1.7 (§6)",
      """
settings { derivations = 4; }
axiom: B(2)A(4,4);
A(x,y) :
    when y <= 3 -> A(x*2, x+y)
    else        -> B(x) A(x/y, 0);
B(x) :
    when x < 1  -> C
    else        -> B(x-1);
"""

      "Fig 1.30a (§6)",
      """
settings { derivations = 6; angle = 22.5; }
ignore: + -;
axiom: Fb[+Fa]Fa[-Fa]Fa[+Fa]Fa;
Fb < Fa -> Fb;
Fa as F;
Fb as F;
"""

      "Fig 1.31a (§6)",
      """
settings { derivations = 30; angle = 22.5; }
ignore: + - F;
axiom: F b F b F b;
a < a > a -> a;
a < a > b -> b[+F b F b];
a < b > a -> b;
a < b > b -> b;
b < a > a -> a;
b < a > b -> b F b;
b < b > a -> a;
b < b > b -> a;
* < + > * -> -;
* < - > * -> +;
"""

      "Fig 1.37b (§6)",
      """
settings { derivations = 10; angle = 86; }
let c = 1;
let p = 0.3;
let q = c - p;
let h = (p*q)^0.5;
axiom: F(1,0);
F(x, 0) -> F(x*p,2) + F(x*h,1) - - F(x*h,1) + F(x*q,0);   (* literal pattern for t = 0 *)
F(x, t) -> F(x, t-1);
"""

      "Fig 2.6a (§6, v0.2)",
      """
settings { derivations = 10; }
let r1 = 0.9;     (* contraction ratio for the trunk *)
let r2 = 0.6;     (* contraction ratio for branches *)
let a0 = 45;      (* branching angle from the trunk *)
let a2 = 45;      (* branching angle for lateral axes *)
let d  = 137.5;   (* divergence angle *)
let wr = 0.707;   (* width decrease rate *)
axiom: A(1, 10);
A(l, w) -> !(w) F(l) [ &(a0) B(l*r2, w*wr) ] /(d) A(l*r1, w*wr);
B(l, w) -> !(w) F(l) [ -(a2) $ C(l*r2, w*wr) ] C(l*r1, w*wr);
C(l, w) -> !(w) F(l) [ +(a2) $ B(l*r2, w*wr) ] B(l*r1, w*wr);
"""

      "Fig 2.8a (§6, v0.2)",
      """
settings {
  derivations = 6;
  tropism = (0, -1, 0);
  elasticity = 0.22;
}
let d1 = 94.74;   (* divergence angle 1 *)
let d2 = 132.63;  (* divergence angle 2 *)
let a  = 18.95;   (* branching angle *)
let lr = 1.109;   (* elongation rate *)
let vr = 1.732;   (* width increase rate *)
axiom: !(1) F(200) /(45) A;
A    -> !(vr) F(50) [ &(a) F(50) A ] /(d1) [ &(a) F(50) A ] /(d2) [ &(a) F(50) A ];
F(l) -> F(l*lr);
!(w) -> !(w*vr);
"""

      "Fig 3.5 Capsella (§6, v0.2)",
      """
settings { derivations = 32; angle = 18; }
axiom: I(9) a(13);
a(t) :
    when t > 0  -> [ &(70) L ] /(137.5) I(10) a(t-1)
    when t == 0 -> [ &(70) L ] /(137.5) I(10) A;
A -> [ &(18) u(4) F F I(10) I(5) X(5) K K K K ] /(137.5) I(8) A;
I(t) :
    when t > 0  -> F I(t-1)
    when t == 0 -> F;
u(t) :
    when t > 0  -> &(9) u(t-1)
    when t == 0 -> &(9);
L -> [ { . - F I(7) + F I(7) + F I(7) } ] [ { . + F I(7) - F I(7) - F I(7) } ];
K -> [ & { . + F I(2) - - F I(2) } ] [ & { . - F I(2) + + F I(2) } ] /(90);
X(t) :
    when t > 0  -> X(t-1)
    when t == 0 -> ^(50) [ [ - G G G G + + [ G G G [ + + G { . ] . ] . ] .
                   + + G G G G . - - G G G . - - G . } ] %;
"""

      "L-system 3.3 Mycelis model III (§6, v0.2)",
      """
settings { derivations = 40; }   (* the book gives no n for model III *)
consider: M S T V;
axiom: I(20) F A(0);
S < A(t) -> T V K;
V < A(t) -> T V K;
A(t) :
    when t > 0  -> A(t-1)
    when t == 0 -> M [ +(30) G ] F /(180) A(2);
S < M -> S;
S > T -> T;
T < G -> F A(2);
V < M -> S;
T > V -> W;
W -> V;
I(t) :
    when t > 0  -> I(t-1)
    when t == 0 -> S;
K as [ '(4) { -(45) f +(90) f +(90) f } ];   (* stand-in flower: a red triangle *)
""" ]

let specExampleTests =
    testList
        "spec examples parse"
        [ for name, src in specExamples -> test name { parseOk src |> ignore } ]

let tokenization =
    testList
        "tokenization (§2.4)"
        [ test "operators between names" { Expect.equal (axiomText "F-F+F") "F - F + F" "" }
          test "maximal munch: FF is one name" { Expect.equal (axiomText "FF") "FF" "" }
          test "space separates names" { Expect.equal (axiomText "F F") "F F" "" }
          test "brackets" { Expect.equal (axiomText "Fb[+Fa]Fa") "Fb [+ Fa] Fa" "" }
          test "// is two symbols" { Expect.equal (axiomText "//") "/ /" "" }
          test "parameters end a module" { Expect.equal (axiomText "B(2)A(4,4)") "B(2) A(4,4)" "" }
          test "word names" { Expect.equal (axiomText "seg F seg") "seg F seg" "" }
          test "tilde then name" { Expect.equal (axiomText "~H(1)") "~ H(1)" "" }
          test "underscore names" { Expect.equal (axiomText "_tmp apex2") "_tmp apex2" "" }
          test "unicode letters" { Expect.equal (axiomText "été F") "été F" "" }
          test "symbols" { Expect.equal (axiomText "+-&^\\/|{}!'~$%.@") "+ - & ^ \\ / | { } ! ' ~ $ % . @" "" }
          test "symbol with parameter" { Expect.equal (axiomText "+(30)!(2)") "+(30) !(2)" "" }
          test "empty axiom (v0.2)" { Expect.equal (axiomText "empty") "" "" }
          test "supplementary-plane letters are one name" { Expect.equal (axiomText "𝐀𝐁 F") "𝐀𝐁 F" "" }
          test "supplementary-plane symbol is one module" { Expect.equal (axiomText "F🌱F") "F 🌱 F" "" }
          test "trivia before a parameter list (Appendix A is token-based)" {
              Expect.equal (axiomText "F (1) G (* c *) (2)") "F(1) G(2)" ""
          }
          test "supplementary-plane predecessor" {
              match parseOk "axiom: 𝐀;\n𝐀 -> F;" |> rulesOf with
              | [ Production(h, _, _) ] -> Expect.equal h.Pred.Name "𝐀" ""
              | r -> failtestf "unexpected %A" r
          }
          test "minus then arrow" {
              let f = parseOk "- -> +;"

              match rulesOf f with
              | [ Production(h, ProdSimple succ, _) ] ->
                  Expect.equal h.Pred.Name "-" ""
                  Expect.equal (showActual succ) "+" ""
              | r -> failtestf "unexpected %A" r
          } ]

let expressions =
    testList
        "expressions (§3.5)"
        [ test "unary minus binds looser than ^" { Expect.equal (exprOk "-2^2") "(-(2^2))" "" }
          test "^ is right-associative" { Expect.equal (exprOk "2^3^2") "(2^(3^2))" "" }
          test "^ takes a unary exponent" { Expect.equal (exprOk "2^-1") "(2^(-1))" "" }
          test "* before +" { Expect.equal (exprOk "1+2*3") "(1+(2*3))" "" }
          test "left-associative -" { Expect.equal (exprOk "1-2-3") "((1-2)-3)" "" }
          test "&& before ||" { Expect.equal (exprOk "a || b && c") "(a||(b&&c))" "" }
          test "! before &&" { Expect.equal (exprOk "!a && b") "((!a)&&b)" "" }
          test "! applies to a relation" { Expect.equal (exprOk "!a < b") "(!(a<b))" "" }
          test "relations" { Expect.equal (exprOk "x+1 <= y*2") "((x+1)<=(y*2))" "" }
          test "!=" { Expect.equal (exprOk "a != b") "(a!=b)" "" }
          test "leading-dot number" { Expect.equal (exprOk ".33") "0.33" "" }
          test "exponent" { Expect.equal (exprOk "1.5e3") "1500" "" }
          test "call" { Expect.equal (exprOk "atan2(y, x)") "atan2(y,x)" "" }
          test "call without args" { Expect.equal (exprOk "f()") "f()" "" }
          test "parentheses" { Expect.equal (exprOk "(p*q)^0.5") "((p*q)^0.5)" "" }
          test "unicode minus in exponents" {
              Expect.equal (exprOk "1e−3") (exprOk "1e-3") ""
              Expect.equal (exprOk "1E−3") "0.001" ""
              Expect.equal (axiomText "F(2.5e−1)") "F(0.25)" ""
          }
          test "unicode operators" { Expect.equal (exprOk "a ≤ b") "(a<=b)" "" }
          test "unicode minus and caret" { Expect.equal (exprOk "a − b ∧ 2") "(a-(b^2))" "" }
          test "non-associative relations" {
              match Parser.parseExpr "1 < 2 < 3" with
              | Ok e -> failtestf "should fail, got %s" (showExpr e)
              | Error _ -> ()
          } ]

let structure =
    testList
        "structure"
        [ test "context head" {
              match parseOk "A(x) < B(y) > C(z) [ D ] * -> E;" |> rulesOf with
              | [ Production(h, ProdSimple _, _) ] ->
                  Expect.equal h.Left [ LModule { Name = "A"; Params = [ PVar("x", { Line = 1; Column = 3 }) ]; Pos = { Line = 1; Column = 1 } } ] ""
                  Expect.equal h.Pred.Name "B" ""

                  match h.Right with
                  | [ RModule c; RBranch [ RModule d ]; RAny ] ->
                      Expect.equal c.Name "C" ""
                      Expect.equal d.Name "D" ""
                  | r -> failtestf "unexpected right context %A" r
              | r -> failtestf "unexpected %A" r
          }
          test "patterns" {
              match parseOk "A(x, 0, -1.5, _, _) -> B;" |> rulesOf with
              | [ Production(h, _, _) ] ->
                  match h.Pred.Params with
                  | [ PVar("x", _); PNum 0.0; PNum -1.5; PWild; PWild ] -> ()
                  | p -> failtestf "unexpected patterns %A" p
              | r -> failtestf "unexpected %A" r
          }
          test "guarded rule" {
              match parseOk "A(t) : when t > 1 -> B when t > 0 -> C else -> D;" |> rulesOf with
              | [ Production(_, ProdGuarded([ b1; b2 ], Some e), _) ] ->
                  Expect.equal (showExpr b1.Guard) "(t>1)" ""
                  Expect.equal (showActual b2.Successor) "C" ""
                  Expect.equal (showActual e) "D" ""
              | r -> failtestf "unexpected %A" r
          }
          test "weighted rule" {
              match parseOk "F : weight .5 -> A when x weight 1 -> B;" |> rulesOf with
              | [ Production(_, ProdWeighted([ w1; w2 ], None), _) ] ->
                  Expect.isNone w1.Guard ""
                  Expect.equal (showExpr w1.Weight) "0.5" ""
                  Expect.equal (w2.Guard |> Option.map showExpr) (Some "x") ""
              | r -> failtestf "unexpected %A" r
          }
          test "guarded weighted rule with else" {
              match parseOk "A(t) : when t > 3 weight 2 -> B(t) else -> C;" |> rulesOf with
              | [ Production(_, ProdWeighted([ _ ], Some _), _) ] -> ()
              | r -> failtestf "unexpected %A" r
          }
          test "interpretation rule" {
              match parseOk "leaf(s) : when s < 1 as F else as G;" |> rulesOf with
              | [ Interpretation(_, InterpGuarded([ _ ], Some _), _) ] -> ()
              | r -> failtestf "unexpected %A" r
          }
          test "free layout: several rules on one line" {
              Expect.equal (parseOk "A -> B; B -> A;" |> rulesOf |> List.length) 2 ""
          }
          test "successor spans lines" {
              match parseOk "A -> B\n  C\n  D;" |> rulesOf with
              | [ Production(_, ProdSimple s, _) ] -> Expect.equal (showActual s) "B C D" ""
              | r -> failtestf "unexpected %A" r
          }
          test "rule positions" {
              let rules = parseOk "settings { angle = 3; }\n\n  A -> B;\nC -> D;" |> rulesOf
              Expect.equal (rules |> List.map Rule.pos) [ { Line = 3; Column = 3 }; { Line = 4; Column = 1 } ] ""
          }
          test "seed is an ordinary name" { parseOk "axiom: seed;\nseed -> F(seed);" |> ignore } ]

let prelude =
    testList
        "prelude (§3.2)"
        [ test "settings, with a position per entry" {
              match
                  parseOk
                      "settings { derivations = 5; angle = 360/7;\n  step = 2; width = 3; taper = 10;\n  tropism = (0, -1, 0); elasticity = 0.22;\n  time = 1.5; width_scale = 1; }"
              with
              | [ Settings(entries, p) ] ->
                  Expect.equal p { Line = 1; Column = 1 } "block"
                  Expect.equal (entries |> List.map SettingEntry.key) SettingKey.all ""

                  Expect.equal
                      (entries |> List.map (fun e -> (SettingEntry.pos e).Line, (SettingEntry.pos e).Column))
                      [ 1, 12; 1, 29; 2, 3; 2, 13; 2, 24; 3, 3; 3, 25; 4, 3; 4, 15 ]
                      "entry positions"

                  match entries[1], entries[5], entries[7], entries[8] with
                  | ScalarEntry(Angle, angle, _),
                    VectorEntry(Tropism, x, y, z, _),
                    ScalarEntry(Time, t, _),
                    ScalarEntry(WidthScale, ws, _) ->
                      Expect.equal (showExpr angle) "(360/7)" ""
                      Expect.equal (List.map showExpr [ x; y; z ]) [ "0"; "(-1)"; "0" ] ""
                      Expect.equal (showExpr t) "1.5" ""
                      Expect.equal (showExpr ws) "1" ""
                  | e -> failtestf "unexpected %A" e
              | r -> failtestf "unexpected %A" r
          }
          test "empty settings block" {
              match parseOk "settings { }" with
              | [ Settings([], _) ] -> ()
              | r -> failtestf "unexpected %A" r
          }
          test "let" {
              match parseOk "let h = (p*q)^0.5;" with
              | [ Let("h", e, _) ] -> Expect.equal (showExpr e) "((p*q)^0.5)" ""
              | r -> failtestf "unexpected %A" r
          }
          test "ignore" {
              match parseOk "ignore: + - F seg;" with
              | [ Ignore(names, _) ] -> Expect.equal (names |> List.map fst) [ "+"; "-"; "F"; "seg" ] ""
              | r -> failtestf "unexpected %A" r
          }
          test "trivia before the colon" { Expect.equal (parseOk "axiom : F;" |> axiomOf |> showActual) "F" "" }
          test "braces in an axiom are turtle symbols" {
              Expect.equal (axiomText "{f+f}") "{ f + f }" ""
          }
          test "interleaved prelude items" {
              let f =
                  parseOk
                      "let a = 1; settings { angle = a; } let b = 2; ignore: F; let c = a + b; axiom: F(c); F -> F;"

              let kinds =
                  f
                  |> List.map (function
                      | Settings _ -> "settings"
                      | Let(n, _, _) -> n
                      | Fn d -> d.Name
                      | Include _ -> "include"
                      | Ignore _ -> "ignore"
                      | Consider _ -> "consider"
                      | Axiom _ -> "axiom"
                      | RuleItem _ -> "rule"
                      | TimedRuleItem _ -> "timed"
                      | Record _ -> "record"
                      | ModuleDeclItem _ -> "module"
                      | Curve _ -> "curve"
                      | Contour _ -> "contour"
                      | Schedule _ -> "schedule"
                      | Group _ -> "group")

              Expect.equal kinds [ "a"; "settings"; "b"; "ignore"; "c"; "axiom"; "rule" ] ""
          }
          test "statements spread over lines" {
              match parseOk "let\n  a\n  =\n  1\n  +\n  2\n;\nignore:\n  +\n  -\n;\nsettings\n{\n angle\n =\n 3\n ;\n}\naxiom:\nF\n;" with
              | [ Let("a", e, _); Ignore(names, _); Settings([ ScalarEntry(Angle, _, p) ], _); Axiom(a, _) ] ->
                  Expect.equal (showExpr e) "(1+2)" ""
                  Expect.equal (names |> List.map fst) [ "+"; "-" ] ""
                  Expect.equal p { Line = 14; Column = 2 } "angle"
                  Expect.equal (showActual a) "F" ""
              | r -> failtestf "unexpected %A" r
          }
          test "several statements on one line" {
              Expect.equal (parseOk "settings { angle = 3; } let a = 1; ignore: F; axiom: F; F -> F; G -> G;" |> List.length) 6 ""
          }
          test "comments between any tokens" {
              let src =
                  "let (* a *) a (* b *) = (* c *) 1 (* d *) ; (* e *) axiom (* f *) : (* g *) F (* h *) ;"
                  + " settings (* i *) { (* j *) angle (* k *) = (* l *) 3 (* m *) ; (* n *) }"

              Expect.equal (parseOk src |> List.length) 3 ""
          }
          test "a prelude statement after a rule parses (the checker rejects it)" {
              Expect.equal (parseOk "A -> B; axiom: A;" |> List.length) 2 ""
          } ]

let lexical =
    testList
        "comments, lines, unicode"
        [ test "nested comments" { parseOk "(* a (* b *) c *) A -> B;" |> ignore }
          test "comment inside a successor" {
              Expect.equal (parseOk "A -> B (* x *) C;" |> rulesOf |> List.length) 1 ""
          }
          test "multi-line comment inside a let" {
              match parseOk "let a = 1 + (* one\n two *) 2;\nA -> B;" with
              | [ Let("a", e, _); RuleItem _ ] -> Expect.equal (showExpr e) "(1+2)" ""
              | r -> failtestf "unexpected %A" r
          }
          test "CRLF line endings" {
              Expect.equal (parseOk "settings { angle = 90; }\r\naxiom: F;\r\nF -> F F;\r\n" |> List.length) 3 ""
          }
          test "leading whitespace" { parseOk "   settings { angle = 90; }" |> ignore }
          test "unicode arrow and minus" {
              match parseOk "F → F−F;" |> rulesOf with
              | [ Production(_, ProdSimple s, _) ] -> Expect.equal (showActual s) "F - F" ""
              | r -> failtestf "unexpected %A" r
          }
          test "unicode caret, tilde, apostrophe" {
              Expect.equal (axiomText "∧∼’") "^ ~ '" ""
          }
          test "comment before a prelude statement" {
              Expect.equal (parseOk "(* note *) axiom: F;" |> List.length) 1 ""
          }
          test "statement after a multi-line comment" {
              Expect.equal (parseOk "(* one\n two *) settings { angle = 90; } axiom: F;" |> List.length) 2 ""
          }
          test "statement after a nested comment" {
              Expect.equal (parseOk "(* a (* b *)\n *)   settings { angle = 90; }\naxiom: F;" |> List.length) 2 ""
          }
          test "byte order mark" { parseOk "﻿settings { angle = 90; }" |> ignore } ]

/// Every reserved word (§2.6, A.1), none of which can be used as a name.
let reservedWords =
    [ "settings"; "let"; "ignore"; "consider"; "axiom"; "include"; "module" ] // declaration keywords
    @ [ "as"; "when"; "else"; "weight"; "at" ] // rule keywords
    @ [ "empty" ] // the empty string
    @ (SettingKey.all |> List.map SettingKey.name)

let errors =
    testList
        "errors"
        [ test "missing ; before the next rule" {
              expectParseError Codes.MissingSemicolon (2, 3) "A -> B C\nD -> E;"
          }
          test "missing ; before a context rule" {
              expectParseError Codes.MissingSemicolon (2, 3) "A -> B\nb < a -> b;"
          }
          test "missing ; before a branch rule" {
              expectParseError Codes.MissingSemicolon (2, 6) "A -> B\nC(x) : when x -> D;"
          }
          test "missing ; before a prelude keyword" {
              expectParseError Codes.MissingSemicolon (2, 1) "A -> B\nlet a = 3;"
          }
          test "missing ; before any prelude statement or interpretation rule" {
              expectParseError Codes.MissingSemicolon (2, 1) "A -> B\nsettings { angle = 3; }"
              expectParseError Codes.MissingSemicolon (2, 1) "A -> B\naxiom: F;"
              expectParseError Codes.MissingSemicolon (2, 1) "A -> B\nignore: F;"
              expectParseError Codes.MissingSemicolon (2, 3) "A -> B\nC as F;"
          }
          test "misplaced keyword in a module string" {
              expectParseError Codes.MisplacedKeyword (1, 8) "A -> B let;"
              expectParseError Codes.MisplacedKeyword (1, 6) "A -> settings;"
              expectParseError Codes.MisplacedKeyword (1, 8) "A -> B axiom;"
              expectParseError Codes.MisplacedKeyword (1, 10) "axiom: A ignore;"
              expectParseError Codes.MisplacedKeyword (1, 8) "A -> B when x -> C;"
              expectParseError Codes.MisplacedKeyword (1, 8) "A -> B weight 1 -> C;"
              expectParseError Codes.MisplacedKeyword (1, 8) "A -> B else -> C;"
              expectParseError Codes.MisplacedKeyword (1, 27) "A : when 1 -> B else -> C else -> D;"
              let d = parseErr "A -> B let;"
              Expect.stringContains d.Message "keyword `let` can't appear in a module string" ""
          }
          test "misplaced keyword in an expression" {
              expectParseError Codes.MisplacedKeyword (1, 11) "let a = 1 let;"
              expectParseError Codes.MisplacedKeyword (1, 11) "let a = 1 when;"
              expectParseError Codes.MisplacedKeyword (1, 11) "let a = 1 as F;"
              expectParseError Codes.MisplacedKeyword (1, 22) "settings { angle = 3 axiom; }"
          }
          test "missing ; at end of file" { expectParseError Codes.MissingSemicolon (1, 7) "A -> B" }
          test "missing ; after let" {
              expectParseError Codes.MissingSemicolon (2, 1) "let a = 1\naxiom: F;"
              expectParseError Codes.MissingSemicolon (2, 1) "let a = 1\nF -> F;"
              expectParseError Codes.MissingSemicolon (1, 10) "let a = 1"
          }
          test "missing ; after ignore:" {
              expectParseError Codes.MissingSemicolon (2, 1) "ignore: F\naxiom: F;"
          }
          test "missing ; after axiom:" {
              expectParseError Codes.MissingSemicolon (2, 3) "axiom: F\nF -> F F;"
              expectParseError Codes.MissingSemicolon (2, 1) "axiom: F\nlet a = 1;"
          }
          test "missing ; after a settings entry" {
              expectParseError Codes.MissingSemicolon (1, 22) "settings { angle = 3 step = 1; }"
              expectParseError Codes.MissingSemicolon (1, 22) "settings { angle = 3 }"
          }
          test "missing }" {
              expectParseError Codes.MissingBrace (2, 1) "settings { angle = 3;\naxiom: F;"
              expectParseError Codes.MissingBrace (2, 1) "settings { angle = 3;\nF -> F;"
              expectParseError Codes.MissingBrace (1, 22) "settings { angle = 3;"
          }
          test "settings needs {" { expectParseError Codes.Syntax (1, 10) "settings angle = 3;" }
          test "unknown setting" { expectParseError Codes.UnknownSetting (1, 12) "settings { foo = 1; }" }
          test "seed isn't a setting" {
              let d = parseErr "settings { seed = 1; }"
              Expect.equal (d.Code, d.Pos) (Codes.UnknownSetting, Some { Line = 1; Column = 12 }) ""
              Expect.stringContains d.Message "--seed" "points at the CLI"
          }
          test "empty ignore:" {
              expectParseError Codes.EmptyIgnore (1, 1) "ignore: ;"
              expectParseError Codes.EmptyIgnore (1, 1) "ignore:;"
          }
          test ": at the start of a statement" { expectParseError Codes.Syntax (1, 1) ": F;" }
          test "axiom without :" { expectParseError Codes.Syntax (1, 7) "axiom F;" }
          test "ignore without :" { expectParseError Codes.Syntax (1, 8) "ignore F;" }
          test "let without =" { expectParseError Codes.Syntax (1, 7) "let x 3;" }
          test "settings entry without =" { expectParseError Codes.Syntax (1, 18) "settings { angle 3; }" }
          test "let with : suggests =" { expectParseError Codes.WrongSeparator (1, 6) "let x: 3;" }
          test "settings entry with : suggests =" {
              expectParseError Codes.WrongSeparator (1, 17) "settings { angle: 3; }"
          }
          test "axiom with = suggests :" { expectParseError Codes.WrongSeparator (1, 7) "axiom = F;" }
          test "ignore with = suggests :" { expectParseError Codes.WrongSeparator (1, 8) "ignore = F;" }
          test "= suggests ==" { expectParseError Codes.UseCOperator (1, 15) "A(t) : when t = 0 -> B;" }
          test "& suggests &&" { expectParseError Codes.UseCOperator (1, 15) "A(t) : when t & 1 -> B;" }
          test "| suggests ||" { expectParseError Codes.UseCOperator (1, 15) "A(t) : when t | 1 -> B;" }
          test "# at the start of the file" { expectParseError Codes.ReservedChar (1, 1) "#angle 3" }
          test "# at the start of a line" { expectParseError Codes.ReservedChar (2, 1) "axiom: F;\n#derivations 3" }
          test "# inside a rule" { expectParseError Codes.ReservedChar (1, 8) "A -> B #C;" }
          test "# inside an axiom" { expectParseError Codes.ReservedChar (1, 10) "axiom: F #;" }
          test "# inside an expression" { expectParseError Codes.ReservedChar (1, 11) "let a = 1 # 2;" }
          test "# inside a settings block" { expectParseError Codes.ReservedChar (1, 12) "settings { # }" }
          test "backtick" { expectParseError Codes.ReservedChar (1, 6) "A -> `B;" }
          test "book left quote" { expectParseError Codes.ReservedChar (1, 6) "A -> ‘B;" }
          test "= in a module string" { expectParseError Codes.ReservedChar (1, 7) "A -> B=C;" }
          test "* in a successor" { expectParseError Codes.ReservedChar (1, 6) "A -> *;" }
          test "reserved words can't be module names" {
              for w in reservedWords do
                  expectParseError Codes.ReservedName (1, 1) $"%s{w} -> B;"
          }
          test "reserved words can't be let names" {
              for w in reservedWords do
                  expectParseError Codes.ReservedName (1, 5) $"let %s{w} = 1;"
          }
          test "reserved words can't be parameter names" {
              for w in reservedWords do
                  expectParseError Codes.ReservedName (1, 3) $"A(%s{w}) -> B;"
          }
          test "keyword in a context" {
              expectParseError Codes.ReservedName (1, 5) "A > when -> B;"
              expectParseError Codes.ReservedName (1, 5) "A < let -> B;"
          }
          test "setting name in a successor or an axiom" {
              expectParseError Codes.ReservedName (1, 8) "A -> B angle;"
              expectParseError Codes.ReservedName (1, 8) "axiom: step;"
          }
          test "setting name in an expression: settings aren't values" {
              expectParseError Codes.ReservedName (1, 31) "settings { angle = 10; step = angle; }"
              expectParseError Codes.ReservedName (1, 11) "A(x) -> B(angle);"
          }
          test "module is an active declaration keyword and include cannot be used as a name" {
              expectParseError Codes.Syntax (1, 10) "include x;"
              expectParseError Codes.InvalidModuleDecl (1, 9) "module A;"
              expectParseError Codes.MisplacedKeyword (1, 6) "A -> include;"
              expectParseError Codes.MisplacedKeyword (1, 6) "A -> module;"
              expectParseError Codes.Syntax (1, 9) "let a = module;"
              expectParseError Codes.MisplacedKeyword (1, 9) "ignore: module;"
          }
          test "number in module mode" { expectParseError Codes.NumberInModuleMode (1, 8) "A -> F 2;" }
          test "number in axiom" { expectParseError Codes.NumberInModuleMode (1, 8) "axiom: 0 1;" }
          test "bracket in left context" { expectParseError Codes.BracketNotAllowed (1, 1) "[A] < B -> C;" }
          test "bracket in ignore" { expectParseError Codes.BracketNotAllowed (1, 11) "ignore: + [;" }
          test "else after an unguarded weight" {
              expectParseError Codes.ElseAfterUnguardedWeight (1, 40) "A : when x weight 1 -> B weight 1 -> C else -> D;"
          }
          test "mixed when and weight branches" {
              expectParseError Codes.MixedBranches (1, 5) "A : when x -> B weight 1 -> C;"
          }
          test "mixed -> and as" { expectParseError Codes.MixedBranches (1, 17) "A : when x -> B when y as C;" }
          test "else with the wrong arrow" { expectParseError Codes.MixedBranches (1, 17) "A : when x as B else -> C;" }
          test "weighted branch after an interpretation branch" {
              expectParseError Codes.MixedBranches (1, 17) "A : when 0 as F weight 1 -> X;"
          }
          test "guarded weighted branch after an interpretation branch" {
              expectParseError Codes.MixedBranches (1, 17) "A : when 0 as F when 1 weight 1 -> X;"
          }
          test "interpretation weights" { expectParseError Codes.MixedBranches (1, 14) "A : weight 1 as B;" }
          test "unterminated comment points at its start" {
              expectParseError Codes.UnterminatedComment (2, 3) "A -> B;\n  (* a (* b *) c"
          }
          test "lone _ as a module" { expectParseError Codes.ReservedName (1, 6) "A -> _;" }
          test "lone _ in an expression" { expectParseError Codes.ReservedName (1, 8) "A -> B(_);" }
          test "lone _ as a let name" { expectParseError Codes.ReservedName (1, 5) "let _ = 1;" }
          test "predecessor is a single module" { expectParseError Codes.Syntax (1, 5) "A B -> C;" }
          test "* can't be a predecessor" { expectParseError Codes.Syntax (1, 3) "* -> C;" }
          test "unclosed [" { expectParseError Codes.Syntax (1, 9) "A -> [ B;" }
          test "unmatched ]" { expectParseError Codes.Syntax (1, 8) "A -> B ];" }
          test "empty parameter list" { expectParseError Codes.Syntax (1, 8) "A -> F();" }
          test "branch list needs a branch" { expectParseError Codes.Syntax (1, 5) "A : else -> B;" }
          test "rule needs an arrow" { expectParseError Codes.Syntax (1, 3) "A ;" } ]

let private successorOf (src: string) =
    match parseOk src |> rulesOf with
    | [ Production(_, ProdSimple s, _) ]
    | [ Interpretation(_, InterpSimple s, _) ] -> s
    | r -> failtestf "unexpected %A" r

let v02 =
    testList
        "v0.2 language"
        [ testList
              "consider:"
              [ test "parses" {
                    match parseOk "consider: M S T V;" with
                    | [ Consider(names, p) ] ->
                        Expect.equal (names |> List.map fst) [ "M"; "S"; "T"; "V" ] ""
                        Expect.equal p { Line = 1; Column = 1 } ""
                    | r -> failtestf "unexpected %A" r
                }
                test "empty" { expectParseError Codes.EmptyConsider (1, 1) "consider: ;" }
                test "brackets can't be listed" { expectParseError Codes.BracketNotAllowed (1, 13) "consider: A [;" }
                test "= suggests :" { expectParseError Codes.WrongSeparator (1, 10) "consider = A;" }
                test "missing ; before consider:" {
                    expectParseError Codes.MissingSemicolon (2, 1) "axiom: F\nconsider: A;"
                } ]

          testList
              "empty"
              [ test "empty successor" { Expect.isEmpty (successorOf "S -> empty;") "" }
                test "empty as successor" { Expect.isEmpty (successorOf "S as empty;") "" }
                test "the book's epsilon is an ordinary letter" {
                    Expect.equal (successorOf "S -> \u03b5;" |> showActual) "\u03b5" "U+03B5 is a module"
                    Expect.equal (axiomText "\u03f5 \u03b5a") "\u03f5 \u03b5a" "U+03F5"
                }
                test "empty in branches" {
                    match parseOk "A : when x -> empty else -> B; C : when y as empty else as empty;" |> rulesOf with
                    | [ Production(_, ProdGuarded([ g ], Some e), _); Interpretation(_, InterpGuarded([ g2 ], Some e2), _) ] ->
                        Expect.isEmpty g.Successor ""
                        Expect.equal (showActual e) "B" ""
                        Expect.isEmpty g2.Successor ""
                        Expect.isEmpty e2 ""
                    | r -> failtestf "unexpected %A" r
                }
                test "empty weighted branch" {
                    match parseOk "A : weight 1 -> empty weight 2 -> A A;" |> rulesOf with
                    | [ Production(_, ProdWeighted([ a; _ ], None), _) ] -> Expect.isEmpty a.Successor ""
                    | r -> failtestf "unexpected %A" r
                }
                test "an empty branch is still [ ]" { Expect.equal (successorOf "A -> B [ ] C;" |> showActual) "B [] C" "" }
                test "a missing successor suggests empty" {
                    expectParseError Codes.EmptyString (1, 6) "S -> ;"
                    expectParseError Codes.EmptyString (1, 6) "S as ;"
                    expectParseError Codes.EmptyString (1, 8) "axiom: ;"
                    expectParseError Codes.EmptyString (1, 7) "axiom:;"
                    expectParseError Codes.EmptyString (1, 15) "A : when x -> else -> B;"
                    expectParseError Codes.EmptyString (1, 25) "A : when x -> B else -> ;"
                    expectParseError Codes.EmptyString (1, 17) "A : weight 1 -> weight 1 -> B;"
                    expectParseError Codes.EmptyString (1, 5) "S ->"
                }
                test "empty must be the whole string" {
                    expectParseError Codes.EmptyString (1, 8) "S -> A empty B;"
                    expectParseError Codes.EmptyString (1, 8) "S -> A empty;"
                    expectParseError Codes.EmptyString (1, 12) "S -> empty B;"
                    expectParseError Codes.EmptyString (1, 12) "S -> empty [ B ];"
                    expectParseError Codes.EmptyString (1, 8) "S -> [ empty ];"
                    expectParseError Codes.EmptyString (1, 10) "axiom: A empty;"
                    expectParseError Codes.EmptyString (1, 14) "axiom: empty %;"
                }
                test "empty isn't a value" { expectParseError Codes.Syntax (1, 11) "A(x) -> B(empty);" }
                test "empty in a context" { expectParseError Codes.ReservedName (1, 5) "A < empty -> B;" }
                test "empty in ignore:" { expectParseError Codes.EmptyString (1, 9) "ignore: empty;" } ]

          testList
              "cut %"
              [ test "in an axiom" { Expect.equal (axiomText "A[B%C]%") "A [B % C] %" "" }
                test "in a production successor" {
                    match successorOf "X -> A [ B % ] %;" with
                    | [ Module _; Branch [ Module _; Cut ]; Cut ] -> ()
                    | s -> failtestf "unexpected %A" s
                }
                test "in a branch of a production" {
                    match parseOk "X : when t -> A % else -> % B; Y : weight 1 -> %;" |> rulesOf with
                    | [ Production(_, ProdGuarded([ g ], Some e), _); Production(_, ProdWeighted([ w ], None), _) ] ->
                        Expect.equal (showActual g.Successor) "A %" ""
                        Expect.equal (showActual e) "% B" ""
                        Expect.equal (showActual w.Successor) "%" ""
                    | r -> failtestf "unexpected %A" r
                }
                test "not in an as successor" {
                    expectParseError Codes.CutNotAllowed (1, 8) "A as B %;"
                    expectParseError Codes.CutNotAllowed (1, 8) "A as [ % ];"
                    expectParseError Codes.CutNotAllowed (1, 15) "A : when x as %;"
                    expectParseError Codes.CutNotAllowed (1, 25) "A : when x as B else as %;"
                }
                test "not in a head" {
                    expectParseError Codes.CutNotAllowed (1, 1) "% -> B;"
                    expectParseError Codes.CutNotAllowed (1, 5) "A < % -> B;"
                    expectParseError Codes.CutNotAllowed (1, 5) "A > % -> B;"
                    expectParseError Codes.CutNotAllowed (1, 7) "A > [ % ] -> B;"
                    expectParseError Codes.CutNotAllowed (1, 1) "% < A -> B;"
                }
                test "not in ignore: or consider:" {
                    expectParseError Codes.CutNotAllowed (1, 9) "ignore: %;"
                    expectParseError Codes.CutNotAllowed (1, 13) "consider: A %;"
                }
                test "no parameters" {
                    expectParseError Codes.CutNotAllowed (1, 7) "A -> %(1);"
                    expectParseError Codes.CutNotAllowed (1, 10) "axiom: % (1);"
                }
                test "% is still the remainder in expressions" {
                    Expect.equal (successorOf "A(x) -> B(x % 2) %;" |> showActual) "B((x%2)) %" ""
                } ]

          testList
              "vector settings"
              [ test "tropism and elasticity" {
                    match parseOk "settings { tropism = (a, -1, sin(30)); elasticity = -0.1; }" with
                    | [ Settings([ VectorEntry(Tropism, x, y, z, _); ScalarEntry(Elasticity, e, _) ], _) ] ->
                        Expect.equal (List.map showExpr [ x; y; z ]) [ "a"; "(-1)"; "sin(30)" ] ""
                        Expect.equal (showExpr e) "(-0.1)" ""
                    | r -> failtestf "unexpected %A" r
                }
                test "a scalar in parentheses is still a scalar" {
                    match parseOk "settings { angle = (1); }" with
                    | [ Settings([ ScalarEntry(Angle, e, _) ], _) ] -> Expect.equal (showExpr e) "1" ""
                    | r -> failtestf "unexpected %A" r
                }
                test "tropism accepts Vec3 expressions and rejects malformed tuples" {
                    // Scalar expressions parse as VectorExprEntry and are rejected by Checker as RP0128.
                    match parseOk "settings { tropism = 1; }" with
                    | [ Settings([ VectorExprEntry(Tropism, Num 1.0, _) ], _) ] -> ()
                    | r -> failtestf "unexpected %A" r

                    match parseOk "settings { tropism = (1); }" with
                    | [ Settings([ VectorExprEntry(Tropism, Num 1.0, _) ], _) ] -> ()
                    | r -> failtestf "unexpected %A" r

                    match parseOk "settings { tropism = -vec3(0, 1, 0); }" with
                    | [ Settings([ VectorExprEntry(Tropism, Neg(Call("vec3", _, _)), _) ], _) ] -> ()
                    | r -> failtestf "unexpected %A" r

                    expectParseError Codes.SettingShape (1, 22) "settings { tropism = (1, 2); }"
                    expectParseError Codes.SettingShape (1, 22) "settings { tropism = (1, 2, 3, 4); }"
                    expectParseError Codes.Syntax (1, 25) "settings { tropism = -(0, 1, 0); }"
                }
                test "other settings take a single value" {
                    expectParseError Codes.SettingShape (1, 20) "settings { angle = (1, 2, 3); }"
                    expectParseError Codes.SettingShape (1, 25) "settings { elasticity = (0.1, 0.2); }"
                }
                test "vectors aren't expressions" {
                    expectParseError Codes.Syntax (1, 11) "let t = (0, -1, 0);"
                    expectParseError Codes.Syntax (1, 33) "settings { tropism = (0, -1, 0) * 2; }"
                }
                test "setting names are reserved" {
                    expectParseError Codes.ReservedName (1, 9) "let a = tropism;"
                    expectParseError Codes.ReservedName (1, 8) "axiom: elasticity;"
                } ] ]

let v03 =
    testList
        "v0.3 language"
        [ testList
              "timed productions"
              [ test "parses TimedRuleItem" {
                    let f = parseOk "let B = 2;\nsettings { time = 1.5; }\naxiom: a(0);\na at B -> a(0) [ +(30) b(0) ];\nb at 1 → empty;"

                    let timed =
                        f
                        |> List.choose (function
                            | TimedRuleItem r -> Some r
                            | _ -> None)

                    Expect.equal timed.Length 2 "two timed rules"
                    Expect.equal timed[0].Name "a" "rule 0 name"
                    Expect.equal timed[0].NamePos { Line = 4; Column = 1 } "rule 0 namePos"
                    Expect.equal (showExpr timed[0].TerminalAge) "B" "rule 0 age"
                    Expect.equal (showActual timed[0].Successor) "a(0) [+(30) b(0)]" "rule 0 succ"
                    Expect.equal timed[1].Name "b" "rule 1 name"
                    Expect.isEmpty timed[1].Successor "rule 1 empty"
                }
                test "missing ; between timed rules" {
                    expectParseError Codes.MissingSemicolon (2, 3) "a at 1 -> a(0)\nb at 2 -> b(0);"
                }
                test "malformed at rules emit RP0024" {
                    expectParseError Codes.InvalidTimedRule (1, 7) "b < a at 1 -> a(0);"
                    expectParseError Codes.InvalidTimedRule (1, 7) "a > b at 1 -> a(0);"
                    expectParseError Codes.InvalidTimedRule (1, 11) "b < a > c at 1 -> a(0);"
                    expectParseError Codes.InvalidTimedRule (1, 6) "a(x) at 1 -> a(0);"
                    expectParseError Codes.InvalidTimedRule (1, 6) "a(0) at 1 -> a(0);"
                    expectParseError Codes.InvalidTimedRule (1, 6) "a(_) at 1 -> a(0);"
                    expectParseError Codes.InvalidTimedRule (1, 8) "a at 1 as F(1);"
                    expectParseError Codes.InvalidTimedRule (1, 8) "a at 1 : when x -> b;"
                    expectParseError Codes.InvalidTimedRule (1, 8) "a at 1 when x -> b;"
                    expectParseError Codes.InvalidTimedRule (1, 8) "a at 1 weight 1 -> b;"
                    expectParseError Codes.InvalidTimedRule (1, 5) "a : at 1 -> b;"
                    expectParseError Codes.InvalidTimedRule (1, 12) "a : when x at 1 -> b;"
                } ]

          testList
              "include"
              [ test "parses include declarations" {
                    match parseOk "include L = \"surfaces/leaf.s\";\naxiom: ~L;" with
                    | [ Include("L", np, "surfaces/leaf.s", p); Axiom _ ] ->
                        Expect.equal np { Line = 1; Column = 9 } "name pos"
                        Expect.equal p { Line = 1; Column = 1 } "stmt pos"
                    | r -> failtestf "unexpected %A" r
                }
                test "double quote remains a symbol in module mode" {
                    Expect.equal (axiomText "\" F \"") "\" F \"" ""
                }
                test "missing ; before and after include" {
                    expectParseError Codes.MissingSemicolon (2, 1) "A -> B\ninclude L = \"leaf.s\";"
                    expectParseError Codes.MissingSemicolon (2, 1) "include L = \"leaf.s\"\naxiom: F;"
                    expectParseError Codes.MissingSemicolon (2, 1) "include L = \"leaf.s\"\nA -> F;"
                }
                test "wrong separator suggests =" {
                    expectParseError Codes.WrongSeparator (1, 11) "include L : \"leaf.s\";"
                }
                test "invalid string literals emit RP0023" {
                    expectParseError Codes.InvalidStringLiteral (1, 13) "include L = \"unterminated;"
                    expectParseError Codes.InvalidStringLiteral (1, 13) "include L = \"\";"
                    expectParseError Codes.InvalidStringLiteral (1, 13) "include L = \"a\nb\";"
                    expectParseError Codes.InvalidStringLiteral (1, 13) "include L = \"a\000b\";"
                }
                test "invalid include names emit RP0119" {
                    expectParseError Codes.InvalidIncludeName (1, 9) "include let = \"a.s\";"
                    expectParseError Codes.InvalidIncludeName (1, 9) "include fn = \"a.s\";"
                    expectParseError Codes.InvalidIncludeName (1, 9) "include angle = \"a.s\";"
                    expectParseError Codes.InvalidIncludeName (1, 9) "include module = \"a.s\";"
                    expectParseError Codes.InvalidIncludeName (1, 9) "include _ = \"a.s\";"
                } ] ]

let bp35 =
    testList
        "BP.3.5 fn declarations"
        [ test "parses single and multi-parameter fn interleaved with prelude" {
              let src =
                  "let a = 1;\nfn sq(x) = x * x;\nsettings { angle = 30; }\nfn blend(u, v, t) = lerp(u, v, smoothstep(0, 1, t));\naxiom: F(sq(a));\nF(x) -> F(blend(x, 2, 0.5));"

              let f = parseOk src

              let fns =
                  f
                  |> List.choose (function
                      | Fn d -> Some d
                      | _ -> None)

              Expect.equal fns.Length 2 "two fn declarations"
              Expect.equal fns[0].Name "sq" "fn 0 name"
              Expect.equal fns[0].Pos { Line = 2; Column = 1 } "fn 0 pos"
              Expect.equal fns[0].NamePos { Line = 2; Column = 4 } "fn 0 namePos"
              Expect.equal (fns[0].Params |> List.map _.Name) [ "x" ] "fn 0 params"

              match fns[0].Body with
              | FnExprBody e -> Expect.equal (showExpr e) "(x*x)" "fn 0 body"
              | FnBlockBody _ -> failtest "expected expression body"

              Expect.equal fns[1].Name "blend" "fn 1 name"
              Expect.equal (fns[1].Params |> List.map _.Name) [ "u"; "v"; "t" ] "fn 1 params"
          }

          test "fn is a fully reserved declaration keyword" {
              expectParseError Codes.ReservedName (1, 1) "fn -> F;"
              expectParseError Codes.ReservedName (1, 1) "fn(x) -> F;"
              expectParseError Codes.ReservedName (1, 5) "let fn = 1;"
              expectParseError Codes.ReservedName (1, 4) "fn fn(x) = x;"
              expectParseError Codes.ReservedName (1, 6) "fn h(fn) = 1;"
              expectParseError Codes.ReservedName (1, 3) "A(fn) -> F;"
              expectParseError Codes.ReservedName (1, 5) "A < fn -> B;"
              expectParseError Codes.MisplacedKeyword (1, 8) "axiom: fn;"
          }

          test "enforces >= 1 parameter and well-formed parameter list (RP0026 / RP0013)" {
              expectParseError Codes.InvalidFn (1, 6) "fn k() = 1;"
              expectParseError Codes.InvalidFn (1, 6) "fn k = 1;"
              expectParseError Codes.InvalidFn (1, 6) "fn k x) = x;"
              expectParseError Codes.InvalidFn (1, 8) "fn k(x = x;"
              expectParseError Codes.InvalidFn (1, 8) "fn k(x y) = x;"
              expectParseError Codes.InvalidFn (1, 9) "fn k(x, ) = x;"
              expectParseError Codes.InvalidFn (1, 6) "fn k(1) = 1;"
              expectParseError Codes.InvalidFn (1, 6) "fn k(-1) = 1;"
              expectParseError Codes.ReservedName (1, 6) "fn k(_) = 1;"
              expectParseError Codes.ReservedName (1, 6) "fn k(let) = 1;"
              expectParseError Codes.ReservedName (1, 6) "fn k(angle) = 1;"
              expectParseError Codes.WrongSeparator (1, 9) "fn k(x) : x;"
          }

          test "missing ; recovery before and after fn (RP0002) and misplaced fn (RP0018)" {
              expectParseError Codes.MissingSemicolon (2, 1) "let a = 1\nfn h(x) = x;\naxiom: F;"
              expectParseError Codes.MissingSemicolon (2, 1) "fn h(x) = x\nfn g(x) = x;\naxiom: F;"
              expectParseError Codes.MissingSemicolon (2, 1) "fn h(x) = x\naxiom: F;"
              expectParseError Codes.MissingSemicolon (2, 1) "axiom: F\nfn h(x) = x;"
              expectParseError Codes.MissingSemicolon (2, 1) "A -> B\nfn h(x) = x;"
              expectParseError Codes.MisplacedKeyword (1, 10) "axiom: F fn G;"
              expectParseError Codes.MisplacedKeyword (1, 11) "let a = 1 fn;"
          }

          test "lexes ?P and ?H query modules in module mode" {
              Expect.equal (axiomText "F?P(0,0,0)A") "F ?P(0,0,0) A" "adjacent F?P(...)A"
              Expect.equal (axiomText "?P(1,2,3)?H(0,1,0)") "?P(1,2,3) ?H(0,1,0)" "adjacent ?P and ?H"
              Expect.equal (axiomText "?P (0, 0, 0) ?H (* c *) (1, 0, 0)") "?P(0,0,0) ?H(1,0,0)" "trivia before ("
              Expect.equal (axiomText "?P ?H") "?P ?H" "bare ?P ?H lexes (arity checked in Checker)"

              match parseOk "ignore: ?P ?H;\nconsider: ?P A;\n?P(x, y, z) < A > ?H(hx, hy, hz) -> ?P(0,0,0) ?H(0,0,0);\n?P(_, y, _) < A as F(y);" with
              | [ Ignore(ign, _); Consider(cons, _); RuleItem(Production(h, _, _)); RuleItem(Interpretation(ih, _, _)) ] ->
                  Expect.equal (ign |> List.map fst) [ "?P"; "?H" ] "ignore list"
                  Expect.equal (cons |> List.map fst) [ "?P"; "A" ] "consider list"
                  Expect.equal h.Left [ LModule { Name = "?P"; Params = [ PVar("x", { Line = 3; Column = 4 }); PVar("y", { Line = 3; Column = 7 }); PVar("z", { Line = 3; Column = 10 }) ]; Pos = { Line = 3; Column = 1 } } ] "prod left"
                  Expect.equal ih.Left [ LModule { Name = "?P"; Params = [ PWild; PVar("y", { Line = 4; Column = 7 }); PWild ]; Pos = { Line = 4; Column = 1 } } ] "as left"
              | r -> failtestf "unexpected %A" r
          }

          test "rejects bare ? and unknown ?X query modules with RP0025" {
              expectParseError Codes.InvalidQuery (1, 8) "axiom: ?;"
              expectParseError Codes.InvalidQuery (1, 8) "axiom: ?(0, 0, 0);"
              expectParseError Codes.InvalidQuery (1, 8) "axiom: ? + F;"
              expectParseError Codes.InvalidQuery (1, 8) "axiom: ?L(0, 0, 0);"
              expectParseError Codes.InvalidQuery (1, 8) "axiom: ?U(0, 0, 0);"
              expectParseError Codes.InvalidQuery (1, 8) "axiom: ?p(0, 0, 0);"
              expectParseError Codes.InvalidQuery (1, 8) "axiom: ?h(0, 0, 0);"
              expectParseError Codes.InvalidQuery (1, 8) "axiom: ?Pos(0, 0, 0);"
              expectParseError Codes.InvalidQuery (1, 8) "axiom: ?P1(0, 0, 0);"
              expectParseError Codes.InvalidQuery (1, 8) "axiom: ?P_(0, 0, 0);"
              expectParseError Codes.InvalidQuery (1, 8) "axiom: ?H2(0, 0, 0);"
              expectParseError Codes.InvalidQuery (1, 8) "axiom: ?PA;"
              expectParseError Codes.InvalidQuery (1, 8) "axiom: ?P𝐀;"
              expectParseError Codes.InvalidQuery (1, 8) "axiom: ??;"
              expectParseError Codes.InvalidQuery (1, 1) "?L(x, y, z) -> empty;"
              expectParseError Codes.InvalidQuery (1, 1) "?L(x, y, z) < A -> B;"
              expectParseError Codes.InvalidQuery (1, 5) "A > ?U(x, y, z) -> B;"
              expectParseError Codes.InvalidQuery (1, 6) "A -> ?L(0, 0, 0);"
              expectParseError Codes.InvalidQuery (1, 9) "ignore: ?L;"
              expectParseError Codes.InvalidQuery (1, 11) "consider: ?U;"
              expectParseError Codes.InvalidQuery (1, 9) "include ?L = \"a.s\";"

              let d = parseErr "axiom: ?Pos(0, 0, 0);"
              Expect.stringContains d.Message "?Pos" "names invalid token"
              Expect.stringContains d.Message "?P" "mentions ?P"
              Expect.stringContains d.Message "?H" "mentions ?H"
          }

          test "error token descriptions and missing semicolon/brace recovery for ?P/?H" {
              expectParseError Codes.MissingSemicolon (2, 1) "let a = 1\n?P(0, 0, 0) -> empty;"
              expectParseError Codes.MissingBrace (2, 1) "settings { angle = 30;\n?P(0, 0, 0) -> empty;"
              expectParseError Codes.MissingSemicolon (2, 1) "axiom: F\ninclude ?P = \"a.s\";"

              let d1 = parseErr "let a = 1\n?P(0, 0, 0) -> empty;"
              Expect.stringContains d1.Message "`?P`" "describeHere reports ?P"

              let d2 = parseErr "A : ?H(0, 0, 0);"
              Expect.equal d2.Code Codes.Syntax "syntax error after :"
              Expect.stringContains d2.Message "`?H`" "describeAt reports ?H"

              // EOF boundary, expression mode, and empty interactions
              expectParseError Codes.InvalidQuery (1, 8) "axiom: ?"
              expectParseError Codes.MissingSemicolon (1, 10) "axiom: ?P"
              expectParseError Codes.Syntax (1, 9) "let a = ?;"
              expectParseError Codes.Syntax (1, 9) "let a = ?P;"
              let dExpr = parseErr "let a = ?P;"
              Expect.stringContains dExpr.Message "`?P`" "describeAt in expression mode reports ?P"
              expectParseError Codes.EmptyString (1, 14) "axiom: empty ?P(0, 0, 0);"
              expectParseError Codes.EmptyString (1, 20) "axiom: ?P(0, 0, 0) empty;"
              expectParseError Codes.InvalidQuery (1, 14) "axiom: empty ?;"
          }

          test "LString.format lossless round-tripping for ?P and ?H" {
              let roundTrip (s: LString.LString) (expected: string) =
                  let text = LString.format s
                  Expect.equal text expected "formatted text"

                  let parsed = parseOk $"axiom: %s{text};" |> axiomOf
                  let expectedText = showActual parsed
                  let actualFromOriginal =
                      s
                      |> Array.map (function
                          | LString.Push -> "["
                          | LString.Pop -> "]"
                          | LString.Cut -> "%"
                          | LString.Mod(n, args) ->
                              if args.Length = 0 then n
                              else
                                  let a = args |> Array.map LString.formatNumber |> String.concat ","
                                  $"%s{n}(%s{a})")
                      |> String.concat " "

                  Expect.equal (expectedText.Replace("[ ", "[").Replace(" ]", "]")) (actualFromOriginal.Replace("[ ", "[").Replace(" ]", "]")) "round-trip tokens"

              roundTrip
                  [| LString.Mod("F", [||])
                     LString.Mod("?P", [| 1.0; 2.0; 3.0 |])
                     LString.Mod("A", [||]) |]
                  "F?P(1,2,3)A"

              roundTrip
                  [| LString.Mod("F", [| 2.0 |])
                     LString.Mod("?P", [| 0.0; 2.0; 0.0 |])
                     LString.Mod("?H", [| 0.0; 1.0; 0.0 |])
                     LString.Mod("B", [||]) |]
                  "F(2)?P(0,2,0)?H(0,1,0)B"

              // Even a 0-arg synthetic ?P before a name inserts a separating space so it never fuses into ?PA.
              roundTrip [| LString.Mod("?P", [||]); LString.Mod("A", [||]) |] "?P A"
          } ]

let p1Keywords =
    let activeP1 =
        [ "record"
          "curve"
          "contour"
          "group"
          "schedule"
          "run"
          "init"
          "finalize"
          "repeat"
          "forward"
          "backward"
          "do"
          "if"
          "for"
          "in"
          "with"
          "mut"
          "return"
          "break"
          "continue"
          "produce"
          "produce_branch"
          "for_children"
          "float"
          "Vec3" ]

    let futureReserved = [ "world"; "material" ]

    testList
        "v1.0-P1 reserved keywords"
        [ test "all 25 P1 keywords and world/material are rejected as module, let, param, and fn names (RP0013)" {
              for w in activeP1 @ futureReserved do
                  expectParseError Codes.ReservedName (1, 1) $"%s{w} -> B;"
                  expectParseError Codes.ReservedName (1, 5) $"let %s{w} = 1;"
                  expectParseError Codes.ReservedName (1, 3) $"A(%s{w}) -> B;"
                  expectParseError Codes.ReservedName (1, 4) $"fn %s{w}(x) = x;"
                  expectParseError Codes.ReservedName (1, 6) $"fn f(%s{w}) = 1;"
          }

          test "world and material are rejected with RP0013 everywhere (matching module)" {
              for w in futureReserved do
                  expectParseError Codes.ReservedName (1, 1) $"%s{w} A;"
                  expectParseError Codes.ReservedName (1, 6) $"A -> %s{w};"
                  expectParseError Codes.ReservedName (1, 9) $"let a = %s{w};"
                  expectParseError Codes.ReservedName (1, 9) $"ignore: %s{w};"
          }

          test "open and closed remain globally unreserved identifiers" {
              let src =
                  """
let open = 1;
let closed = 2;
fn blend_oc(open, closed) = open + closed;
axiom: open(closed) closed(open);
open(x) -> closed(blend_oc(x, 1));
closed(y) -> F(y);
"""

              let ast = parseOk src
              Expect.equal ast.Length 6 "open and closed parsed cleanly as identifiers"
          } ]

[<Tests>]
let tests =
    testList
        "Parser"
        [ specExampleTests
          tokenization
          expressions
          structure
          prelude
          lexical
          errors
          v02
          v03
          bp35
          p1Keywords ]
