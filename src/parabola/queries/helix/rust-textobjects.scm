(
  (attribute_item)* @function.around
  .
  [
    (function_item
      body: (_) @function.inside)
    (function_signature_item)
  ] @function.around
)

(closure_expression
  body: (_) @function.inside) @function.around

(
  (attribute_item
    (attribute
      (identifier) @_test_attribute)) @test.around
  .
  ; Allow trailing attributes such as #[should_panic], and comments.
  [
    (attribute_item) @test.around
    (line_comment) @test.around
  ]*
  .
  (function_item
    body: (_) @test.inside) @test.around
  (#eq? @_test_attribute "test")
)

(
  (attribute_item)* @class.around
  .
  [
    (struct_item body: (_)? @class.inside)
    (enum_item body: (_) @class.inside)
    (union_item body: (_) @class.inside)
    (trait_item body: (_) @class.inside)
    (impl_item body: (_) @class.inside)
  ] @class.around
)

(parameters
  ((_) @parameter.inside . ","? @parameter.around) @parameter.around)

(type_parameters
  ((_) @parameter.inside . ","? @parameter.around) @parameter.around)

(type_arguments
  ((_) @parameter.inside . ","? @parameter.around) @parameter.around)

(closure_parameters
  ((_) @parameter.inside . ","? @parameter.around) @parameter.around)

(arguments
  ((_) @parameter.inside . ","? @parameter.around) @parameter.around)

(field_initializer_list
  ((_) @parameter.inside . ","? @parameter.around) @parameter.around)

[
  (line_comment)
  (block_comment)
] @comment.inside

(line_comment)+ @comment.around

(block_comment) @comment.around

(array_expression
  (_) @entry.around)

(tuple_expression
  (_) @entry.around)

(tuple_pattern
  (_) @entry.around)

; Commonly used vec macro initializer is special cased
(macro_invocation
  (identifier) @_id (token_tree (_) @entry.around)
  (#eq? @_id "vec"))

(enum_variant) @entry.around

(field_declaration
  (_) @entry.inside) @entry.around

(field_initializer
  (_) @entry.inside) @entry.around

(shorthand_field_initializer) @entry.around
