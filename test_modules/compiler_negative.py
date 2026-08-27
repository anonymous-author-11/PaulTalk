class CompilerNegativeTestsMixin:
    def test_duplicate_class_definition(self):
            mini_code = """
            class Animal {}
            class Animal {}  // Second declaration
            """
            self.compile_fails(mini_code, "Class Animal already declared", "dup_class")

    def test_abstract_class_instantiation(self):
            mini_code = """
            class Animal {
                def init() {}
                abstract def speak() {}
            }
            def test() {
                x = Animal.new(); // Abstract class instantiation
            }
            """
            self.compile_fails(mini_code, "Cannot instantiate class Animal with abstract method speak", "abstract_class_instantiation")

    def test_assign_type_mismatch(self):
            mini_code = """
            def test() {
                x : i32 = 6.0; // Type mismatch
            }
            """
            self.compile_fails(mini_code, "Can't cast f64 to i32", "assign_type_mismatch")

    def test_assign_void_expression(self):
            mini_code = """
            def void_return() {}
            def test() {
                x = void_return(); // void_return() returns void
            }
            """
            self.compile_fails(mini_code, "Assignment impossible: right hand side expression has no value.", "assign_void_expression")

    def test_assign_void_field(self):
            mini_code = """
            class Box {
                @text : String

                def init() {
                    @text = "";
                }

                def clear() {}

                def set() {
                    @text = self.clear();
                }
            }
            """
            self.compile_fails(mini_code, "Assignment impossible: right hand side expression has no value.", "assign_void_field")

    def test_binary_op_different_types(self):
            mini_code = """
            def test() {
                x : i32 = 5;
                y : f64 = 5.0;
                z = x + y; // Different types
            }
            """
            self.compile_fails(mini_code, "tried to use ADD on different types", "binary_op_different_types")

    def test_bitwise_op_non_integer_types(self):
            mini_code = """
            def test() {
                x : f64 = 5.0;
                y : f64 = 5.0;
                z = x bit_and y; // Non-integer types
            }
            """
            self.compile_fails(mini_code, "bit_and only works on integers", "bitwise_op_non_integer_types")

    def test_class_def_lowercase_name(self):
            mini_code = """
            class animal {}
            """
            self.compile_fails(mini_code, "Class names should be capitalized.", "lowercase_class_name")

    def test_region_decl_requires_region_type(self):
            mini_code = """
            class Bad {
                $x : i32

                def init() {}
            }
            """
            self.compile_fails(mini_code, "Region variable $x must have type Region", "region_decl_type")

    def test_missing_class_region(self):
            mini_code = """
            class Bad {
                @value : Object

                regions { self == value }
            }
            """
            expected = "Referenced region value does not exist in class Bad. Did you mean @value?"
            self.compile_fails(mini_code, expected, "missing_class_region")

    def test_function_no_alias(self):
            mini_code = """
            class Box {
                def init() {}
            }

            def alias(left : Box, right : Box) {
                right = left;
            } ~> no_alias
            """
            self.compile_fails(mini_code, "makes regions left and right identical", "function_no_alias")

    def test_method_all_alias(self):
            mini_code = """
            class Item {
                def init() {}
            }

            class Box {
                @item : Item

                def init(@item : Item) {}
                def inspect() -> i32 { return 1; } ~> all_alias
            }

            def inspect(box : Box) -> i32 {
                return box.inspect();
            } ~> no_alias
            """
            self.compile_fails(mini_code, "makes regions box and box.item identical", "method_all_alias")

    def test_scoped_alias_required(self):
            mini_code = """
            import std;

            class Holder {
                $value : Region
                @value : String

                regions { $value == @value }

                def init(@value : String) {}

                def get() -> String {
                    return @value;
                } ~> { ret == $value }
            }

            def touch(value : Holder) {
            } ~> all_alias

            def read(keep : Holder, touched : Holder) -> String {
                touch(touched);
                return keep.get();
            } ~> { ret == keep$value }
            """
            self.compile_fails(mini_code, "makes regions touched and touched.value identical", "scoped_alias_required")

    def test_downcast_regions(self):
            mini_code = """
            class Data {
                def init() {}
            }

            class Pair {
                @left : Data
                @right : Data

                setters @left, @right

                def init(@left : Data, @right : Data) {}
            }

            def use(obj : Object, right : Data) {
                if obj is Pair { obj.right() = right; }
            } ~> no_alias
            """
            self.compile_fails(mini_code, "makes regions obj and right identical", "downcast_regions")

    def test_class_def_inconsistent_hierarchy(self):
            mini_code = """
            class A {}
            class B {}
            class C extends A, B {}
            class D extends B, A {}
            class E extends C, D {} // Inconsistent order
            """
            self.compile_fails(mini_code, "Inconsistent hierarchy for class E.", "inconsistent_hierarchy")

    def test_indexation_non_integer_index(self):
            mini_code = """
            def test() {
                tuple = (1, 2, 3);
                x = tuple.[5.0]; // Non-integer index
            }
            """
            self.compile_fails(mini_code, "Tuple indexation currently only supported with integer literals.", "indexation_non_integer_index")

    def test_cocreate_first_arg_not_function(self):
            mini_code = """
            def test() {
                x = Coroutine.new(5); // 5 is not a function
            }
            """
            self.compile_fails(mini_code, "The first argument to Coroutine.new should be a function", "cocreate_first_arg_not_function")

    def test_duplicate_function_definition(self):
            mini_code = """
            def foo() {}
            def foo() {}  // Second declaration
            """
            self.compile_fails(mini_code, "Function foo already declared", "dup_func")

    def test_function_def_capitalized_name(self):
            mini_code = """
            def Foo() {}
            """
            self.compile_fails(mini_code, "Function names should not be capitalized.", "capitalized_func_name")

    def test_function_def_missing_return(self):
            mini_code = """
            def foo() -> i32 {
                x = 5;
            }
            """
            self.compile_fails(mini_code, "Function declares return type i32 yet has no return statement.", "func_missing_return")

    def test_init_method_arg_count_mismatch(self):
            mini_code = """
            class Test {
                def init(x : i32) {}
            }
            def test() {
                t : Test = Test.new(); // Arg count mismatch
            }"""
            self.compile_fails(mini_code, "No init method in class Test matches the argument types", "init_method_arg_count_mismatch")

    def test_function_call_arg_not_subtype(self):
            mini_code = """
            def foo(x : i32) {}
            def test() {
                foo(5.0); // Arg not subtype
            }"""
            self.compile_fails(mini_code, "argument type f64 not subtype of declared parameter type i32", "function_call_arg_not_subtype")

    def test_call_extra_arg(self):
            mini_code = """
            def foo(x : i32) {}
            def test() {
                foo(1, 2);
            }"""
            self.compile_fails(mini_code, "Wrong number of arguments for foo", "call_extra_arg")

    def test_call_missing_arg(self):
            mini_code = """
            def foo(x : i32) {}
            def test() {
                foo();
            }"""
            self.compile_fails(mini_code, "Wrong number of arguments for foo", "call_missing_arg")

    #def test_type_params_distinct(self):
    #        mini_code = """
    #        class Box[A, B] {
    #            @x : B
    #            def init(@x : B) {}
    #            def bad() -> A { return @x; }
    #        }
    #        """
    #        self.compile_fails(mini_code, "returned value of invalid type", "type_params_distinct")

    def test_break_statement_outside_loop(self):
            mini_code = """
            def test() {
                break; // Break outside loop
            }
            """
            self.compile_fails(mini_code, "Can't break when not in loop", "break_statement_outside_loop")

    def test_undefined_variable(self):
            mini_code = """
            def test() {
                y = x;  // x not declared
            }
            """
            self.compile_fails(mini_code, "identifier x not previously declared", "undef_var")

    def test_function_call_function_not_declared(self):
            mini_code = """
            def test() {
                nonExistentFunction(); // Function not declared
            }
            """
            self.compile_fails(mini_code, "Function nonExistentFunction has not been declared.", "function_call_function_not_declared")

    def test_namespace_exports(self):
        cases = [
            (
                "cross_kind",
                {
                    "main.mini": "class Box { def init() {} }\nalias Box = i32;\nvalue : Box = 1;\n",
                },
                "Box is ambiguous in namespace main.",
            ),
            (
                "entity_parent",
                {
                    "inner.mini": "def answer() -> i32 { return 1; }\n",
                    "main.mini": "import inner.answer;\nvalue = inner.answer();\n",
                },
                "identifier inner not previously declared",
            ),
            (
                "hide_local",
                {
                    "helper.mini": "no_export hidden;\ndef visible() -> i32 { return 1; }\ndef hidden() -> i32 { return 2; }\n",
                    "main.mini": "import helper;\nvisible();\nhidden();\n",
                },
                "Function hidden has not been declared.",
            ),
            (
                "hide_import",
                {
                    "inner.mini": "def answer() -> i32 { return 42; }\n",
                    "wrapper.mini": "import inner;\nno_export answer;\n",
                    "main.mini": "import wrapper;\nanswer();\n",
                },
                "Function answer has not been declared.",
            ),
            (
                "entity_ambiguous",
                {
                    "a.mini": "def dup() -> i32 { return 1; }\n",
                    "b.mini": "def dup() -> i32 { return 2; }\n",
                    "wrapper.mini": "import a;\nimport b;\n",
                    "main.mini": "import wrapper.dup;\n",
                },
                "multiple exported entities named dup",
            ),
            (
                "export_missing_target",
                {"main.mini": "export missing;\ndef answer() -> i32 { return 1; }\n"},
                "missing is not visible here and cannot be exported.",
            ),
            (
                "dotted_readd",
                {
                    "inner.mini": "def answer() -> i32 { return 42; }\n",
                    "wrapper.mini": "import inner;\nexport inner.answer;\ndef answer() -> i32 { return 1; }\n",
                    "main.mini": "import wrapper;\nanswer();\n",
                },
                "Function answer has multiple declarations",
            ),
            (
                "export_ambiguous",
                {
                    "a.mini": "def dup() -> i32 { return 1; }\n",
                    "b.mini": "def dup() -> i32 { return 2; }\n",
                    "main.mini": "import a;\nimport b;\nexport dup;\n",
                },
                "dup is ambiguous and cannot be exported without qualification.",
            ),
            (
                "no_export_missing_target",
                {"main.mini": "no_export missing;\ndef answer() -> i32 { return 1; }\n"},
                "missing is not visible here and cannot be exported.",
            ),
            (
                "no_export_import_entity_ambiguous",
                {
                    "helper.mini": "def helper() -> i32 { return 1; }\n",
                    "main.mini": "import helper;\nno_export helper;\n",
                },
                "helper is ambiguous and cannot be exported without qualification.",
            ),
        ]
        self.assert_project_fail_cases(cases)

    def test_namespace_imports(self):
        cases = [
            (
                "import_after_export",
                {
                    "util.mini": "def helper() -> i32 { return 1; }\n",
                    "main.mini": "export answer;\nimport util;\ndef answer() -> i32 { return 1; }\n",
                },
                "import declarations must appear before export declarations and other top-level statements.",
            ),
            (
                "import_after_body",
                {
                    "util.mini": "def helper() -> i32 { return 1; }\n",
                    "main.mini": "alias Count = i32;\nimport util;\n",
                },
                "import declarations must appear before export declarations and other top-level statements.",
            ),
            (
                "export_after_body",
                {"main.mini": "def answer() -> i32 { return 1; }\nexport answer;\n"},
                "export declarations must appear after imports and before other top-level statements.",
            ),
            (
                "root_conflict",
                {
                    "util.mini": "def helper() -> i32 { return 1; }\n",
                    "main.mini": "import util;\ndef util() -> i32 { return 1; }\n",
                },
                "conflicts with imported namespace util",
            ),
            (
                "nested_conflict",
                {
                    "pkg/types.mini": "class Box { def init() {} }\n",
                    "main.mini": "import pkg.types;\ndef pkg() -> i32 { return 1; }\n",
                },
                "conflicts with imported namespace pkg",
            ),
            (
                "sibling_closed",
                {
                    "pkg/types.mini": "def keep() -> i32 { return 1; }\n",
                    "pkg/other.mini": "def escape() -> i32 { return 2; }\n",
                    "main.mini": "import pkg.types;\nvalue = pkg.other.escape();\n",
                },
                "pkg.other is not an imported namespace here.",
            ),
            (
                "local_shadow_blocks_qual",
                {
                    "pkg/types.mini": "def make() -> i32 { return 1; }\n",
                    "main.mini": "import pkg.types;\npkg = 0;\nvalue = pkg.types.make();\n",
                },
                "Unsupported dotted access on value pkg.",
            ),
            (
                "dotted_noexport",
                {
                    "inner.mini": "def answer() -> i32 { return 42; }\n",
                    "wrapper.mini": "import inner;\nno_export answer;\n",
                    "main.mini": "import wrapper;\nvalue = wrapper.inner.answer();\n",
                },
                "has no exported entity named inner",
            ),
            (
                "file_folder",
                {
                    "foo.mini": "def value() -> i32 { return 1; }\n",
                    "foo/bar.mini": "def other() -> i32 { return 2; }\n",
                    "main.mini": "import foo;\n",
                },
                "both a file and folder exist",
            ),
            (
                "public_import_cycle",
                {
                    "foo.mini": "import bar;\ndef foo() -> i32 { return 1; }\n",
                    "bar.mini": "import foo;\ndef bar() -> i32 { return 2; }\n",
                    "main.mini": "import foo;\n",
                },
                "creates a cycle in the dependency graph.",
            ),
        ]
        self.assert_project_fail_cases(cases)

    def test_os_variant_contracts(self):
        files = {
            "util.windows.mini": "def used(x : i32) -> i32 { return x; }\ndef unused() -> i32 { return 1; }\n",
            "util.posix.mini": "def used(x : String) -> i32 { return 2; }\ndef unused(x : i32) -> i32 { return x; }\n",
            "main.mini": "import util;\nunused = 0;\n",
        }
        self.typecheck_project(files)
        files["main.mini"] = "import util;\nused(1);\n"
        self.compile_project_fails(files, "Function used has incompatible declarations", "os_variant_contract")

        files = {
            "touch.windows.mini": "extern def touch(left : String, right : String) ~> { all_alias(left, right) }\n",
            "touch.posix.mini": "extern def touch(left : String, right : String) ~> { all_alias(right, left) }\n",
            "main.mini": "import touch;\ntouch(\"left\", \"right\");\n",
        }
        self.typecheck_project(files)

        files = {
            "types.windows.mini": "class Box { @value : i32 def init(@value : i32) {} def get() -> i32 { return @value; } }\n",
            "types.posix.mini": "class Box { @value : i32 def init(@value : i32) {} def get() -> String { return \"value\"; } }\n",
            "main.mini": "import types;\nvalue = 0;\n",
        }
        self.typecheck_project(files)
        files["main.mini"] = "import types;\nbox = Box{1};\n"
        self.typecheck_project(files)
        files["main.mini"] = "import types;\ndef read(box : Box) -> i32 { return box.get(); }\n"
        self.compile_project_fails(files, "Method Box.get has an incompatible contract", "os_variant_method")

        files["types.posix.mini"] = "class Box { @value : i64 def init(@value : i64) {} def get() -> i32 { return 1; } }\n"
        files["main.mini"] = "import types;\nbox = Box{1};\n"
        self.compile_project_fails(files, "Class Box has incompatible layouts", "os_variant_layout")

        files = {
            "types.windows.mini": "alias Number = i32;\n",
            "types.posix.mini": "alias Number = i64;\n",
            "main.mini": "import types;\nvalue = 0;\n",
        }
        self.typecheck_project(files)
        files["main.mini"] = "import types;\nvalue : Number = 1;\n"
        self.compile_project_fails(files, "Alias Number has a different meaning", "os_variant_alias")

        files = {
            "common.mini": "def value() -> i32 { return 1; }\n",
            "facade.windows.mini": "import common;\n",
            "facade.posix.mini": "value = 0;\n",
            "main.mini": "import facade;\nvalue = 0;\n",
        }
        self.typecheck_project(files)
        files["main.mini"] = "import facade;\nfacade.value();\n"
        self.compile_project_fails(files, "Function value is not defined as a function", "os_variant_reexport")

    def test_namespace_folders(self):
        cases = [
            (
                "index_omit",
                {
                    "pkg/visible.mini": "def visible() -> i32 { return 1; }\n",
                    "pkg/hidden.mini": "def hidden() -> i32 { return 2; }\n",
                    "pkg/index.mini": "import visible;\n",
                    "main.mini": "import pkg;\nvisible();\nhidden();\n",
                },
                "Function hidden has not been declared.",
            ),
            (
                "index_ambiguous",
                {
                    "pkg/a.mini": "def dup() -> i32 { return 1; }\n",
                    "pkg/b.mini": "def dup() -> i32 { return 2; }\n",
                    "pkg/index.mini": "import a;\nimport b;\n",
                    "main.mini": "import pkg;\nvalue = pkg.dup();\n",
                },
                "ambiguous in Folder namespace pkg.",
            ),
            (
                "folder_hide",
                {
                    "pkg/visible.mini": "def visible() -> i32 { return 1; }\n",
                    "pkg/hidden.mini": "def hidden() -> i32 { return 2; }\n",
                    "pkg/index.mini": "import visible;\n",
                    "main.mini": "import pkg;\nvalue = pkg.hidden();\n",
                },
                "has no exported entity named hidden",
            ),
            (
                "child_closed",
                {
                    "pkg/sub/deep.mini": "def deep() -> i32 { return 2; }\n",
                    "main.mini": "import pkg;\nvalue = pkg.sub.deep();\n",
                },
                "has no exported entity named sub",
            ),
            (
                "index_closed",
                {
                    "pkg/index.mini": "def hidden() -> i32 { return 2; }\n",
                    "main.mini": "import pkg;\nvalue = pkg.index.hidden();\n",
                },
                "has no exported entity named index",
            ),
            (
                "folder_ambiguous",
                {
                    "pkg/a.mini": "def dup() -> i32 { return 1; }\n",
                    "pkg/b.mini": "def dup() -> i32 { return 2; }\n",
                    "main.mini": "import pkg;\nvalue = pkg.dup();\n",
                },
                "ambiguous in Folder namespace pkg.",
            ),
            (
                "value_ambiguous",
                {
                    "pkg/a.mini": "def dup() -> i32 { return 1; }\n",
                    "pkg/b.mini": "def dup() -> i32 { return 2; }\n",
                    "main.mini": "import pkg;\nprint(pkg.dup.call());\n",
                },
                "ambiguous in Folder namespace pkg.",
            ),
            (
                "alias_ambiguous",
                {
                    "pkg/a.mini": "alias Num = i32;\n",
                    "pkg/b.mini": "alias Num = i64;\n",
                    "main.mini": "import pkg;\nvalue : pkg.Num = 1;\n",
                },
                "ambiguous in Folder namespace pkg.",
            ),
        ]
        self.assert_project_fail_cases(cases)

    def test_namespace_types(self):
        cases = [
            (
                "alias_arguments",
                {
                    "pkg/types.mini": "alias Num = i32;\n",
                    "main.mini": "import pkg.types;\nvalue : pkg.types.Num[i64] = 1;\n",
                },
                "does not take type parameters",
            ),
            (
                "type_value",
                {
                    "util.mini": "class Box { def init() {} }\n",
                    "main.mini": "import util;\nvalue = util.Box;\n",
                },
                "Bare type reference is not an expression",
            ),
            (
                "alias_arity",
                {
                    "pkg/types.mini": "class Box[T] { def init() {} }\n",
                    "main.mini": "import pkg.types;\nalias Bad = pkg.types.Box[i32, i64];\n",
                },
                "Wrong number of type parameters for Box: expected 1.",
            ),
            (
                "bound_arity",
                {
                    "pkg/types.mini": "class Box[T] { def init() {} }\n",
                    "main.mini": "import pkg.types;\nclass Holder[T] where T <: pkg.types.Box[i32, i64] { def init() {} }\n",
                },
                "Wrong number of type parameters for Box: expected 1.",
            ),
            (
                "super_arity",
                {
                    "pkg/types.mini": "class Box[T] { def init() {} }\n",
                    "main.mini": "import pkg.types;\nclass Child extends pkg.types.Box[i32, i64] { def init() {} }\n",
                },
                "Wrong number of type parameters for Box: expected 1.",
            ),
            (
                "alias_parent",
                {
                    "pkg/types.mini": "alias Num = i32;\n",
                    "main.mini": "import pkg.types;\nclass Child extends pkg.types.Num { def init() {} }\n",
                },
                "Cannot extend non-class type i32.",
            ),
            (
                "split_assign",
                {
                    "a/box.mini": "class Box { @x : i32 def init(@x : i32) {} }\n",
                    "b/box.mini": "class Box { @x : i32 def init(@x : i32) {} }\n",
                    "main.mini": "import a.box;\nimport b.box;\nfirst : a.box.Box = a.box.Box{1};\nsecond : b.box.Box = first;\n",
                },
                "Can't cast Box to Box",
            ),
            (
                "other_string",
                {
                    "pkg/text.mini": "class String { def init() {} }\n",
                    "main.mini": "import pkg.text;\nvalue : pkg.text.String = 1 as pkg.text.String;\n",
                },
                "Can't cast i32 to String",
            ),
            (
                "reserved_buffer_name",
                {"main.mini": "class Buffer[T] { def init() {} }\n"},
                "Class name Buffer is reserved.",
            ),
            (
                "reserved_coroutine_name",
                {"main.mini": "class Coroutine { def init() {} }\n"},
                "Class name Coroutine is reserved.",
            ),
            (
                "reserved_self_class",
                {"main.mini": "class Self { def init() {} }\n"},
                "Class name Self is reserved.",
            ),
            (
                "reserved_self_alias",
                {"main.mini": "alias Self = i32;\n"},
                "Alias name Self is reserved.",
            ),
            (
                "reserved_tuple_name",
                {"main.mini": "class Tuple[T] { def init() {} }\n"},
                "Class name Tuple is reserved.",
            ),
        ]
        self.assert_project_fail_cases(cases)

    def test_buffer_indexation_invalid_index_type(self):
            mini_code = """
            def test() {
                buf : Buffer[i32] = Buffer[i32].new(10);
                x : f64 = 5.0;
                y = buf.[x]; // Invalid index type
            }
            """
            self.compile_fails(mini_code, "Indexation currently only supported with integers.", "buffer_indexation_invalid_index_type")

    def test_inplace_assignment_invalid_field(self):
            mini_code = """
            class Test {
                def test() {
                    @y = 5; // Field y does not exist
                }
            }
            """
            self.compile_fails(mini_code, "field @y not in class Test", "inplace_assignment_invalid_field")

    def test_self_reference_in_init(self):
            mini_code = """
            class Test {
                def init() {
                    x = self;  // Invalid self reference
                }
            }
            """
            self.compile_fails(mini_code, "Cannot refer to 'self' within .init()", "self_in_init")

    def test_field_identifier_field_not_declared(self):
            mini_code = """
            class Test {
                def test() {
                    x = @z; // Field z not declared
                }
            }
            """
            self.compile_fails(mini_code, "field @z used but not declared in class Test", "field_identifier_field_not_declared")

    def test_method_call_invalid_receiver_type(self):
            mini_code = """
            def test() {
                x : i32 = 5;
                x.method(); // Invalid receiver type
            }
            """
            self.compile_fails(mini_code, "receiver type i32 for method call .method is not an object", "method_call_invalid_receiver_type")

    def test_box_put_bad_type(self):
            mini_code = """
            class Animal {
                def init() {}
            }
            class Car {
                def init() {}
            }
            class Box[T] {
                def init() {}
                def put(value : T) {}
            }
            def test() {
                box = Box[Animal].new();
                box.put(Car{});
            }
            """
            self.compile_fails(mini_code, "there exists no overload of method Box[Animal].put compatible with argument types", "box_put_bad_type")

    def test_same_arg_types(self):
            mini_code = """
            class Probe {
                def init() {}
                def same[T](left : T, right : T) {}
            }
            def test() {
                probe = Probe{};
                probe.same(1, "x");
            }
            """
            self.compile_fails(mini_code, "there exists no overload of method Probe.same compatible with argument types", "same_arg_types")

    def test_class_method_call_abstract_method(self):
            mini_code = """
            class Animal {
                abstract def Self.speak() {}
            }
            def test() {
                Animal.speak(); // Abstract method call
            }
            """
            self.compile_fails(mini_code, "Class method Animal.speak has an abstract overload, and cannot be called directly.", "class_method_call_abstract_method")

    def test_var_decl_capitalized_name(self):
            mini_code = """
            def test() {
                VarX : i32 = 5;
            }
            """
            self.compile_fails(mini_code, "Variables should not be capitalized.", "capitalized_var_decl")

    def test_new_expression_class_not_declared(self):
            mini_code = """
            def test() {
                t = NonExistentClass.new(); // Class not declared
            }
            """
            self.compile_fails(mini_code, "Class NonExistentClass has not been declared.", "new_expression_class_not_declared")

    def test_class_method_call_class_not_declared(self):
            mini_code = """
            def test() {
                NonExistentClass.staticMethod(); // Class not declared
            }
            """
            self.compile_fails(mini_code, "Class NonExistentClass has not been declared.", "class_method_call_class_not_declared")

    def test_for_loop_never_terminate(self):
            mini_code = """
            class TestIterable {
                def init() {}
                def iterator() -> TestIterator {
                    return TestIterator.new();
                }
            }
            class TestIterator {
                def init() {}
                def next() -> i32 {
                    return 5;
                }
            }
            def test() {
                iterable = TestIterable.new();
                for i in iterable {} // .next() does not return a union
            }
            """
            self.compile_fails(mini_code, "For-loop would never terminate.", "for_loop_never_terminate")

    def test_field_decl_capitalized_name(self):
            mini_code = """
            class Test {
                @FieldY : i32
            }
            """
            self.compile_fails(mini_code, "Fields should not be capitalized", "capitalized_field_decl")

    def test_class_method_call_no_overload(self):
            mini_code = """
            class Test {}
            def test() {
                Test.method_does_not_exist(); // No overload
            }
            """
            self.compile_fails(mini_code, "there exists no overload of class method Test.method_does_not_exist compatible with argument types", "class_method_call_no_overload")

    def test_method_def_capitalized_name(self):
            mini_code = """
            class Test {
                def MethodX() {}
            }
            """
            self.compile_fails(mini_code, "Method names should not be capitalized.", "capitalized_method_name")

    def test_method_def_missing_body(self):
            mini_code = """
            class Test {
                def value() -> i32
            }
            """
            self.compile_fails(mini_code, "Non-abstract method must have a body.", "method_missing_body")

    def test_method_def_init_returns_value(self):
            mini_code = """
            class Test {
                def init() -> i32 {
                    return 5;
                }
            }
            """
            self.compile_fails(mini_code, "init should not return anything", "init_returns_value")

    def test_function_literal_invalid_arg_type(self):
            mini_code = """
            import core;
            def test_func(x : i32) {}
            def test() {
                test_func.call("hello"); // Invalid arg type
            }"""
            self.compile_fails(mini_code, "argument type String not subtype of declared parameter type i32", "function_literal_call_invalid_arg_type")

    def test_continue_statement_outside_loop(self):
            mini_code = """
            def test() {
                continue; // Continue outside loop
            }
            """
            self.compile_fails(mini_code, "Can't continue when not in loop", "continue_statement_outside_loop")

    def test_new_expression_invalid_type_params(self):
            mini_code = """
            class Test {}
            class Pair[T, U] where T <: Test {}
            def test() {
                p = Pair[i32, f64].new(); // Invalid type params
            }"""
            self.compile_fails(mini_code, "Class Pair cannot be instantiated with types", "new_expression_invalid_type_params")

    def test_function_literal_call_invalid_method(self):
            mini_code = """
            def test_func(x : i32) {}
            def test() {
                test_func.nonexistent_method(); // Invalid method
            }"""
            self.compile_fails(mini_code, "Method nonexistent_method not available for type Function", "function_literal_call_invalid_method")

    def test_coroutine_call_invalid_arg_type(self):
            mini_code = """
            def counter() yields i32 { yield(5); }
            def test() {
                x = Coroutine.new(counter);
                y = x.call("hello"); // Invalid arg type
            }"""
            self.compile_fails(mini_code, "Coroutine.call() expects a", "coroutine_call_invalid_arg_type")

    def test_override_invalid_param_type(self):
            mini_code = """
            class Animal {
                def speak(volume : f64) {}
            }
            class Dog extends Animal {
                def speak(volume : i32) {} // Invalid param type
            }
            """
            self.compile_fails(mini_code, "Overriding method Dog.speak: parameter volume with type i32 is not a subtype", "override_invalid_param_type")

    def test_array_context_bad_elem(self):
            mini_code = """
            import array;

            class Operation { def init() {} }
            class Addition extends Operation { def init() {} }
            class Multiplication extends Operation { def init() {} }

            bad = [Addition{}] as Array[Multiplication];
            """
            expected = "Inferred element type of array literal (Addition) is not a subtype of specified type (Multiplication)"
            self.compile_fails(mini_code, expected, "array_context_bad")

    def test_array_cast_nonliteral(self):
            mini_code = """
            import array;

            class Operation { def init() {} }
            class Addition extends Operation { def init() {} }

            additions = [Addition{}];
            bad = additions as Array[Operation];
            """
            self.compile_fails(mini_code, "Can't cast Array[Addition] to Array[Operation]", "array_cast_nonliteral")

    def test_coroutine_call_too_many_args(self):
            mini_code = """
            def counter() yields i32 { yield(5); }
            def test() {
                x = Coroutine.new(counter);
                y = x.call(5, 6); // Too many args
            }"""
            self.compile_fails(mini_code, "Coroutine.call() takes only one argument.", "coroutine_call_too_many_args")

    def test_override_unexpected_return_type(self):
            mini_code = """
            class Animal {
                def speak() {}
            }
            class Dog extends Animal {
                def speak() -> i32 { return 0; } // Invalid return type present
            }
            """
            self.compile_fails(mini_code, "Overriding method Dog.speak should not have a return type.", "override_invalid_return_type_present")

    def test_function_literal_call_too_few_args(self):
            mini_code = """
            def test_func(x : i32) {}
            def test() {
                test_func.call(); // Too few args
            }"""
            self.compile_fails(mini_code, "number of arguments to .call() (0) incompatible with reciever type Function", "function_literal_call_too_few_args")

    def test_override_missing_return_type(self):
            mini_code = """
            class Animal {
                def speak() -> i32 { return 0; }
            }
            class Dog extends Animal {
                def speak() {} // Invalid return type missing
            }
            """
            self.compile_fails(mini_code, "Overriding method Dog.speak should have a return type.", "override_invalid_return_type_missing")

    def test_override_return_type_not_subtype(self):
            mini_code = """
            class Animal {
                def speak() -> f64 { return 0.0; }
            }
            class Dog extends Animal {
                def speak() -> i32 { return 0; } // Invalid return type not subtype
            }
            """
            self.compile_fails(mini_code, "Overriding method Dog.speak: return type i32 not a subtype", "override_invalid_return_type_subtype")

    def test_coroutine_call_invalid_method(self):
            mini_code = """
            def counter() yields i32 { yield(5); }
            def test() {
                x = Coroutine.new(counter);
                y = x.nonexistent_method(); // Invalid method
            }"""
            self.compile_fails(mini_code, "Method nonexistent_method not available for type Coroutine.", "coroutine_call_invalid_method")

    def test_coroutine_result_no_return_type(self):
            mini_code = """
            def counter() yields i32 { yield(5); } // No return type
            def test() {
                x = Coroutine.new(counter);
                y = x.result(); // No return type
            }"""
            self.compile_fails(mini_code, "Coroutine has no return type.", "Coroutine has no return type.")

    def test_coroutine_result_too_many_args(self):
            mini_code = """
            def counter() -> i32 yields i32 { yield(5); return 6; }
            def test() {
                x = Coroutine.new(counter);
                y = x.result(5); // Too many args
            }"""
            self.compile_fails(mini_code, "Coroutine.result() takes no arguments.", "coroutine_result_too_many_args")

    def test_create_buffer_invalid_size_type(self):
            mini_code = """
            def test() {
                buf : Buffer[i32] = Buffer[i32].new(5.0); // Invalid size type
            }"""
            self.compile_fails(mini_code, "Buffer creation takes an integer as argument, not f64.", "create_buffer_invalid_size_type")

    def test_method_def_missing_return(self):
            mini_code = """
            class Test {
                def method() -> i32 {
                    x = 5;
                }
            }
            """
            self.compile_fails(mini_code, "Method declares return type i32 yet has no return statement.", "method_missing_return")

    def test_range_literal_invalid_arg_type(self):
            mini_code = """
            import range;
            def test() {
                x : f64 = 5.0;
                r = x...10; // Invalid range arg type
            }
            """
            self.compile_fails(mini_code, "Range literals take i32 arguments, not f64 and i32", "range_literal_invalid_arg_type")

    def test_if_union_type_check_not_allowed(self):
            mini_code = """
            def test() {
                x : i32 | f64 = 5;
                if x is i32 | f64 {} // Union type check not allowed yet
            }"""
            self.compile_fails(mini_code, "Cannot type-check i32 | f64 yet.", "if_statement_union_type_check_not_allowed")

    def test_expr_or_narrowing(self):
            mini_code = """
            def test() {
                x : i32 | Nil = 2;
                if x is i32 or (x % 2) == 0 {}
            }"""
            self.compile_fails(mini_code, "Operator MOD not available between types", "expr_or_narrowing")

    def test_init_field_not_initialized(self):
            mini_code = """
            class Test {
                @x : i32
                def init() {} // Field x not initialized
            }
            """
            self.compile_fails(mini_code, "field @x not properly initialized for class Test.", "init_field_not_initialized")

    def test_for_loop_invalid_iterable_type(self):
            mini_code = """
            def test() {
                x : i32 = 5;
                for i in x {} // Invalid iterable type
            }
            """
            self.compile_fails(mini_code, "For-loop iterable must be an object with a .iterator() method, not i32", "for_loop_invalid_iterable_type")

    def test_return_statement_outside_function(self):
            mini_code = """
            return 5;
            """
            self.compile_fails(mini_code, "can only have return statements in functions", "return_statement_outside_function")

    def test_invalid_splat(self):
            mini_code = """
                import io;

                x = 5;
                broadcast = 4.0 of x;
                IO.print(broadcast.[3]);
            """
            self.compile_fails(mini_code, "left-hand side of 'of' literal must be an integer literal", "invalid_splat")

    def test_invalid_ramp(self):
            mini_code = """
                import io;

                x = 5;
                broadcast = 4.0 from x;
                IO.print(broadcast.[3]);
            """
            self.compile_fails(mini_code, "left-hand side of 'from' literal must be an integer literal", "invalid_ramp")

    def test_invalid_if_condition(self):
            mini_code = """
                import io;

                x = 5;
                if x { IO.print(7); }
            """
            self.compile_fails(mini_code, "condition of if-statement must be a Bool, not i32", "invalid_if_condition")

    def test_invalid_while_condition(self):
            mini_code = """
                import io;

                x = 5;
                while x { IO.print(7); }
            """
            self.compile_fails(mini_code, "condition of while-statement must be a Bool, not i32", "invalid_while_condition")

    def test_invalid_assignment_target(self):
        mini_code = """
            def foo() -> i32 { return 1; }
            foo() = 2;
        """
        self.compile_fails(mini_code, "Invalid assignment target", "invalid_assignment_target")

    def test_invalid_assignment_target_qualified(self):
        files = {
            "util.mini": "class Box { def init() {} }\n",
            "main.mini": "import util;\nutil.Box = 1;\n",
        }
        self.compile_project_fails(files, "Invalid assignment target", "invalid_assignment_target_qualified")
