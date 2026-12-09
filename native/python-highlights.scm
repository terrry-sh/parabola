; Parabola's separate decorator and f-string conversion styles.
(decorator "@" @decorator)
(decorator [(identifier) @decorator (attribute attribute: (identifier) @decorator)])
(decorator (call function: [(identifier) @decorator (attribute attribute: (identifier) @decorator)]))
(type_conversion) @constant.character.escape
(format_expression ["{" "}"] @punctuation.special)
(format_specifier ":" @punctuation.special)

(binary_operator operator: "@" @operator)
