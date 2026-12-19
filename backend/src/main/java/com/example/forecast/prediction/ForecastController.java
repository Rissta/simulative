package com.example.forecast.prediction;

import com.example.forecast.prediction.dto.ForecastForm;
import com.example.forecast.prediction.dto.ForecastPage;
import org.springframework.stereotype.Controller;
import org.springframework.ui.Model;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestParam;

import java.security.Principal;

@Controller
class ForecastController {
    private final ForecastService forecasts;

    ForecastController(ForecastService forecasts) {
        this.forecasts = forecasts;
    }

    @GetMapping("/")
    String home(Model view, Principal principal) {
        return render(view, principal, forecasts.form());
    }

    @GetMapping("/login")
    String login(Principal principal) {
        return principal == null ? "login" : "redirect:/parser";
    }

    @PostMapping("/forecast")
    String predict(@RequestParam String selection, @RequestParam String title, @RequestParam(defaultValue = "") String brand,
                   @RequestParam(defaultValue = "") String description, @RequestParam(defaultValue = "") String price,
                   Model view, Principal principal) {
        var form = new ForecastForm(selection, title, brand, description, price);
        return render(view, principal, forecasts.predict(form));
    }

    private String render(Model view, Principal principal, ForecastPage page) {
        var form = page.form();
        view.addAttribute("admin", principal != null);
        view.addAttribute("marketOptions", page.markets());
        view.addAttribute("forecastReady", page.forecastReady());
        view.addAttribute("selection", form.selection());
        view.addAttribute("title", form.title());
        view.addAttribute("brand", form.brand());
        view.addAttribute("description", form.description());
        view.addAttribute("descriptionLimit", ForecastService.DESCRIPTION_LIMIT);
        view.addAttribute("price", form.price());
        view.addAttribute("result", page.result());
        view.addAttribute("marketName", page.marketName());
        view.addAttribute("descriptionPending", page.descriptionPending());
        view.addAttribute("forecastError", page.error());
        return "forecast";
    }
}
