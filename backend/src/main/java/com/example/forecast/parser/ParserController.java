package com.example.forecast.parser;

import com.example.forecast.parser.dto.JobsView;
import com.example.forecast.parser.dto.ParserState;
import com.example.forecast.prediction.ForecastService;
import org.springframework.http.HttpStatus;
import org.springframework.http.ResponseEntity;
import org.springframework.stereotype.Controller;
import org.springframework.ui.Model;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestParam;
import org.springframework.web.bind.annotation.ResponseBody;
import org.springframework.web.multipart.MultipartFile;

import java.io.IOException;
import java.util.Map;
import java.util.UUID;

@Controller
class ParserController {
    private final ParserJobs jobs;
    private final ForecastService forecasts;

    ParserController(ParserJobs jobs, ForecastService forecasts) {
        this.jobs = jobs;
        this.forecasts = forecasts;
    }

    @GetMapping("/parser")
    String dashboard(Model model) {
        model.addAttribute("defaultTarget", ParserJobs.DEFAULT_TARGET);
        model.addAttribute("maxDescriptionBatch", ParserJobs.MAX_DESCRIPTION_BATCH);
        return "parser";
    }

    @GetMapping("/parser/state")
    @ResponseBody
    ParserState state() {
        var view = jobs.view();
        return new ParserState(view.job(), view.quotas(), forecasts.summary().orElse(null));
    }

    @PostMapping("/parser/run")
    @ResponseBody
    ResponseEntity<?> run(@RequestParam String marketplace, @RequestParam String operation,
                          @RequestParam int target, @RequestParam(defaultValue = "true") boolean withDescriptions,
                          @RequestParam(required = false) MultipartFile file) {
        try {
            return ResponseEntity.accepted().body(jobs.start(marketplace, operation, target, withDescriptions, file));
        } catch (IllegalArgumentException invalid) {
            return ResponseEntity.badRequest().body(Map.of("message", invalid.getMessage()));
        } catch (IllegalStateException busy) {
            return ResponseEntity.status(HttpStatus.CONFLICT).body(Map.of("message", busy.getMessage()));
        } catch (IOException failure) {
            return ResponseEntity.internalServerError().body(Map.of("message", failure.getMessage()));
        }
    }

    @PostMapping("/parser/stop")
    @ResponseBody
    JobsView stop(@RequestParam UUID id) {
        return jobs.stop(id);
    }

}
