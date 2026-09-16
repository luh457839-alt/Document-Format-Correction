using System.Text.Json;
using DocumentFormat.OpenXml.Packaging;
using DocumentFormat.OpenXml.Validation;

return await ValidatorProgram.RunAsync(args);

internal static class ValidatorProgram
{
    private static readonly JsonSerializerOptions JsonOptions = new()
    {
        PropertyNamingPolicy = JsonNamingPolicy.CamelCase
    };

    public static Task<int> RunAsync(string[] args)
    {
        if (args.Length != 1 || string.IsNullOrWhiteSpace(args[0]))
        {
            Write(new ValidationOutput(false, [new ValidationIssue("E_INPUT_REQUIRED", "Exactly one DOCX path is required.", null, null)], []));
            return Task.FromResult(2);
        }

        var inputPath = Path.GetFullPath(args[0]);
        if (!File.Exists(inputPath))
        {
            Write(new ValidationOutput(false, [new ValidationIssue("E_INPUT_NOT_FOUND", $"DOCX does not exist: {inputPath}", null, null)], []));
            return Task.FromResult(2);
        }

        try
        {
            using var document = WordprocessingDocument.Open(inputPath, false);
            var errors = new OpenXmlValidator(DocumentFormat.OpenXml.FileFormatVersions.Microsoft365)
                .Validate(document)
                .Select(error => new ValidationIssue(
                    error.ErrorType.ToString(),
                    error.Description ?? "Open XML validation error.",
                    error.Part?.Uri.ToString(),
                    error.Path?.XPath))
                .ToArray();
            Write(new ValidationOutput(errors.Length == 0, errors, []));
            return Task.FromResult(errors.Length == 0 ? 0 : 1);
        }
        catch (Exception error)
        {
            Write(new ValidationOutput(false, [new ValidationIssue("E_OPENXML_OPEN_FAILED", error.Message, null, null)], []));
            return Task.FromResult(1);
        }
    }

    private static void Write(ValidationOutput output) => Console.WriteLine(JsonSerializer.Serialize(output, JsonOptions));
}

internal sealed record ValidationIssue(string Code, string Message, string? PartPath, string? XmlPath);
internal sealed record ValidationOutput(bool Valid, IReadOnlyList<ValidationIssue> Errors, IReadOnlyList<ValidationIssue> Warnings);
